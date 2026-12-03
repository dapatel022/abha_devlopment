"""Plan 05 task 7: ceilings per PHONE (KNOWN-BUGS NB-017; rulings P5-18, P5-19; owner decision OD-4) — per (SENDER,
phone) since review round 1 (ruling G-1; tests/test_plan05_round1.py). Orders (family apps only): at most
ORDERS_PER_PHONE_PER_DAY from one app to one phone in a rolling 24 hours (429, nothing created). Texts: ESSENTIAL patient
texts are always sent and counted; ROUTINE ones above PATIENT_TEXTS_PER_PHONE_PER_DAY (per sender) are HELD (no message,
no new link) and summed up in ONE text per (sender, phone) the next morning (09:00 India time). Nothing a caller does
resets a ceiling."""

import asyncio
import re
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import text

from tests.family_helpers import fam_headers, family_body, family_world, move_holds_back, place_family
from tests.orders_helpers import H, body, count, key_headers, latest_link, messages_to, place
from tests.results_helpers import add_report
from tests.test_order_timers import age, sweep

PHONE = "+919812300801"


async def _texts_today(phone, sender):
    from app.db import SessionLocal
    from app.messaging.ceiling import texts_today
    async with SessionLocal() as s:
        return await texts_today(s, phone, sender.member_id)


async def _holds(owner_conn):
    return [tuple(r) for r in (await owner_conn.execute(text(
        "SELECT held_on, held_count, summary_sent_at IS NOT NULL FROM phone_text_holds ORDER BY held_on"))).all()]


async def test_orders_per_phone_ceiling_per_family_app(client, make_member_key, owner_conn, monkeypatch):
    """Review round 1 (G-1): the family app's own orders count; a clinic's orders neither count nor are refused."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDERS_PER_PHONE_PER_DAY", 3)
    f = await family_world(client, make_member_key, owner_conn)
    await place(client, key_headers(f.clinic), body(f.doctor_id, phone=PHONE))
    for n in range(3):
        await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE, ref=f"m{n}"))
    before = tuple([await count(owner_conn, f"SELECT count(*) FROM {t}")
                    for t in ("orders", "patients", "outgoing_messages")])
    r = await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE, ref="m9"), expect=429)
    assert r["detail"]["code"] == "TOO_MANY_ORDERS_FOR_PHONE"
    after = tuple([await count(owner_conn, f"SELECT count(*) FROM {t}")
                   for t in ("orders", "patients", "outgoing_messages")])
    assert after == before
    await place(client, key_headers(f.clinic), body(f.doctor_id, phone=PHONE))          # a doctor's order: never refused
    await place_family(client, f.app, family_body("ASK_PATIENT", phone="+919812300802", ref="m8"))   # another phone


async def test_order_ceiling_holds_under_concurrency(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDERS_PER_PHONE_PER_DAY", 3)
    f = await family_world(client, make_member_key, owner_conn)

    async def one(n):
        return await client.post("/api/v1/orders", json=family_body("ASK_PATIENT", phone=PHONE, ref=f"race-{n}"),
                                 headers={**fam_headers(f.app), "Idempotency-Key": f"ceiling-race-{n:04d}"})
    results = await asyncio.gather(*(one(n) for n in range(5)))
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 201, 201, 429, 429], [r.text for r in results]
    assert await count(owner_conn, "SELECT count(*) FROM orders") == 3


async def test_routine_texts_held_above_ceiling_essential_never(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    f = await family_world(client, make_member_key, owner_conn)
    reminded = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE, ref="m1")))["id"]
    at_lab = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=PHONE, ref="m2")))["id"]
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{at_lab}/{step}", headers=H(f.near))).status_code == 200
    assert await _texts_today(PHONE, f.app) == 1                # the ORDER_LINK
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 1)
    await age(owner_conn, reminded, 25)
    assert (await sweep())["reminded"] == 1                     # the reminder is recorded (the app's flag) ...
    assert [t for t, _b in await messages_to(PHONE)] == ["ORDER_LINK"]        # ... but not texted: held
    assert [h[1:] for h in await _holds(owner_conn)] == [(1, False)]
    # ESSENTIAL texts go out above the ceiling and are counted: critical, completion, correction, withdrawal.
    first = await add_report(client, H(f.near), at_lab, ["CBC"], critical=True)
    second = await add_report(client, H(f.near), at_lab, ["HBA1C", "LIPID"])
    await owner_conn.execute(text("UPDATE orders SET result_texted_at = now() - interval '1 hour' WHERE id = :o"),
                             {"o": at_lab})
    from tests.results_helpers import correct
    await correct(client, H(f.near), at_lab, second["id"], tests=["HBA1C", "LIPID"])
    r = await client.post(f"/api/v1/lab/orders/{at_lab}/reports/{first['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(f.near))
    assert r.status_code == 200, r.text
    templates = [t for t, _b in await messages_to(PHONE)]
    for essential in ("CRITICAL_RESULT_PATIENT", "RESULT_CORRECTED", "RESULT_WITHDRAWN"):
        assert essential in templates, (essential, templates)
    # Review round 1 (G-5): the critical text carried the results link; the completion inside the merge window became
    # the RESULT_UPDATED follow-up (E-5) — no separate RESULT_READY, nothing held.
    assert templates.count("RESULT_READY") == 0
    assert await _texts_today(PHONE, f.app) == len(templates)
    assert (await _holds(owner_conn))[0][1] == 1                 # only the reminder (G-2: no results text held)


async def test_held_routine_text_keeps_the_previous_link(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("CHOSEN_IN_APP", f.near, phone=PHONE)))["id"]
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(f.near))).status_code == 200
    await add_report(client, H(f.near), order_id, ["CBC"])          # partial: a RESULT link, texted
    token = await latest_link(PHONE)
    links = await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o", o=order_id)
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    await add_report(client, H(f.near), order_id, ["HBA1C"])         # partial again: routine → held
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE order_id = :o", o=order_id) == links
    assert (await client.post("/api/v1/patient-links/peek", json={"token": token})).status_code == 200
    assert await latest_link(PHONE) == token


async def test_one_summary_per_phone_per_day_under_concurrent_sweeps(client, make_member_key, owner_conn,
                                                                     monkeypatch):
    from app.config import get_settings
    from app.messaging import ceiling
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE)))["id"]
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    await age(owner_conn, order_id, 25)
    await sweep()
    assert len(await _holds(owner_conn)) == 1
    # Today's holds are never summed up today.
    monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_HOUR_IST", 0)
    await sweep()
    assert "PHONE_DAILY_SUMMARY" not in [t for t, _b in await messages_to(PHONE)]
    # Yesterday's (India date), before 09:00 India time: not yet.
    await move_holds_back(owner_conn)
    monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_HOUR_IST", 24)
    await sweep()
    assert "PHONE_DAILY_SUMMARY" not in [t for t, _b in await messages_to(PHONE)]
    # After the hour: exactly one, even with two sweeps at once.
    monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_HOUR_IST", 0)
    from app.db import SessionLocal

    async def run():
        async with SessionLocal() as s, s.begin():
            return await ceiling.send_morning_summaries(s)
    sent = await asyncio.gather(run(), run())
    assert sorted(sent) == [0, 1]
    summaries = [b for t, b in await messages_to(PHONE) if t == "PHONE_DAILY_SUMMARY"]
    # Review round 2 (H-8): no "open the latest link" promise; round 3 (J-3): the order by its reference, with an
    # instruction that works in its state (waiting for a lab: the account holder's app sends a new link).
    from app.orders.service import short_ref
    assert summaries == ["Since our last message you had more updates about your lab orders than we text in one day. "
                         f"Lab order {short_ref(uuid.UUID(order_id))}: to choose a lab, press \"Text me a new link\" on your "
                         "order page, or open Family App - TEST ONLY to get a "
                         "new link."]
    assert (await _holds(owner_conn))[0][2] is True
    await sweep()
    assert len([1 for t, _b in await messages_to(PHONE) if t == "PHONE_DAILY_SUMMARY"]) == 1


async def test_nothing_resets_the_phone_ceiling(client, make_member_key, owner_conn):
    f = await family_world(client, make_member_key, owner_conn)
    first = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE)))["id"]
    seen = await _texts_today(PHONE, f.app)
    steps = [
        lambda: place_family(client, f.app, family_body("DECIDE_LATER", phone=PHONE, ref="m2")),
        lambda: client.post(f"/api/v1/orders/{first}/resend-link", headers=fam_headers(f.app)),
        lambda: place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE, ref="m3")),
    ]
    for step in steps:
        await step()
        now = await _texts_today(PHONE, f.app)
        assert now > seen
        seen = now


def test_every_patient_template_is_classified():
    from app.messaging.ceiling import PATIENT_TEMPLATES, TextClass, text_class
    from app.messaging.models import MessageTemplate
    from tests.test_family_wording import DRIVEN
    assert {t.value for t in PATIENT_TEMPLATES} >= DRIVEN | {"PHONE_DAILY_SUMMARY"}
    assert MessageTemplate.OTP not in PATIENT_TEMPLATES
    assert not any(t.value.startswith(("CRITICAL_RESULT_DOCTOR", "CRITICAL_NO_DOCTOR_LAB", "CRITICAL_UNREACHED"))
                   for t in PATIENT_TEMPLATES)
    routine = {t for t in PATIENT_TEMPLATES if text_class(t) == TextClass.ROUTINE}
    assert {t.value for t in routine} == {"ORDER_REMINDER", "ORDER_STALLED", "RESULT_OVERDUE"}
    assert text_class(MessageTemplate.RESULT_UPDATED) == TextClass.ESSENTIAL   # final review, Important 1
    assert text_class(MessageTemplate.RESULT_READY, complete=False) == TextClass.ROUTINE
    assert text_class(MessageTemplate.RESULT_READY, complete=True) == TextClass.ESSENTIAL
    assert text_class(MessageTemplate.ORDER_CHOOSE_AGAIN, why="not_accepted") == TextClass.ROUTINE
    for why in ("declined", "released", "did_not_respond", "unavailable"):
        assert text_class(MessageTemplate.ORDER_CHOOSE_AGAIN, why=why) == TextClass.ESSENTIAL


async def test_phone_text_status_cli_shows_digests_only(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    f = await family_world(client, make_member_key, owner_conn)
    order_id = (await place_family(client, f.app, family_body("ASK_PATIENT", phone=PHONE)))["id"]
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    await age(owner_conn, order_id, 25)
    await sweep()
    backend = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-m", "app.cli", "phone-text-status"], cwd=str(backend), capture_output=True,
                       text=True, env={**__import__("os").environ})
    assert r.returncode == 0, r.stderr
    assert "9812300801" not in r.stdout and "0801" not in r.stdout
    assert re.search(r"\b[0-9a-f]{12}\b", r.stdout) and "held 1" in r.stdout
