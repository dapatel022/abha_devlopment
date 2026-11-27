"""Plan 05 task 4: an order with no doctor never says "your doctor" or "your clinic" (rulings P5-15, P5-21) — on any
path that texts the patient or shows the patient page."""

import inspect
import itertools
import re

from sqlalchemy import text

from tests.family_helpers import fam_headers, family_app, family_body, family_world, place_family
from tests.orders_helpers import H, messages_to
from tests.results_helpers import add_report, correct
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order

FORBIDDEN = ("doctor has", "your doctor", "Your doctor", "Dr.", "your clinic", "Your clinic")
APP_TEXT = "Family App - TEST ONLY"       # how the app's name reads in a text (dashes normalised)
#: The texts that say who ordered: each must name the app instead.
ORDERING = {"ORDER_LINK", "ORDER_SENT", "ORDER_CANCELLED"}
_phones = itertools.count(9812300601)


def _phone() -> str:
    return f"+91{next(_phones)}"


async def _lab(client, lab, order_id, *steps, expect=200, **json):
    for step in steps:
        r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(lab), json=json or None)
        assert r.status_code == expect, (step, r.text)


async def _order(client, app, mode="CHOSEN_IN_APP", lab=None, **kw):
    phone = _phone()
    o = await place_family(client, app, family_body(mode, lab, phone=phone, ref=f"r{phone[-4:]}", **kw))
    return o["id"], phone


async def test_no_doctor_wording_on_every_patient_path(client, make_member_key, owner_conn, operator_key,
                                                       monkeypatch):
    f = await family_world(client, make_member_key, owner_conn)
    near, app = f.near, f.app
    phones: list[str] = []
    pages: list[str] = []

    async def order(*a, **kw):
        order_id, phone = await _order(client, *a, **kw)
        phones.append(phone)
        return order_id, phone

    # creation: link, code
    linked, linked_phone = await order(app, "ASK_PATIENT")
    await order(app, "DECIDE_LATER")
    # reminder, then expiry
    await age(owner_conn, linked, 25)
    assert (await sweep())["reminded"] == 1
    patient = await open_order(client, linked_phone)
    pages.append((await client.get("/api/v1/patient/order", headers=patient)).text)
    await age(owner_conn, linked, 169)
    assert (await sweep())["expired"] == 1
    # not accepted in time; did not respond
    slow, _ = await order(app, lab=near)
    await age(owner_conn, slow, 25)
    assert (await sweep())["not_accepted"] == 1
    silent, _ = await order(app, lab=near)
    await age(owner_conn, silent, 73)
    assert (await sweep())["returned"] == 1
    # decline; release; stall; recollection; cancel by the app; resend by the app (SENT and waiting)
    declined, _ = await order(app, lab=near)
    await _lab(client, near, declined, "decline", reason="NO_CAPACITY")
    released, _ = await order(app, lab=near)
    await _lab(client, near, released, "accept")
    await _lab(client, near, released, "release", reason="NO_CAPACITY")
    stalled, _ = await order(app, lab=near)
    await _lab(client, near, stalled, "accept")
    await age(owner_conn, stalled, 73)
    assert (await sweep())["stalled"] == 1
    await _lab(client, near, stalled, "sample-collected")
    await _lab(client, near, stalled, "recollection-needed", reason="SAMPLE_HAEMOLYSED")
    cancelled, _ = await order(app, lab=near)
    r = await client.post(f"/api/v1/orders/{cancelled}/cancel", json={"reason": "PATIENT_REQUEST"},
                          headers=fam_headers(app))
    assert r.status_code == 200, r.text
    resent_sent, _ = await order(app, lab=near)
    resent_waiting, _ = await order(app, "ASK_PATIENT")
    for order_id in (resent_sent, resent_waiting):
        r = await client.post(f"/api/v1/orders/{order_id}/resend-link", headers=fam_headers(app))
        assert r.status_code == 202, r.text
    # results: partial, complete, corrected, merged update, withdrawn; not performed; overdue; critical
    reported, _ = await order(app, lab=near)
    await _lab(client, near, reported, "accept", "sample-collected")
    first = await add_report(client, H(near), reported, ["CBC"])
    second = await add_report(client, H(near), reported, ["HBA1C", "LIPID"])
    await owner_conn.execute(text("UPDATE orders SET result_texted_at = now() - interval '1 hour' WHERE id = :o"),
                             {"o": reported})
    fixed = await correct(client, H(near), reported, second["id"], tests=["HBA1C", "LIPID"])
    await correct(client, H(near), reported, fixed["id"], tests=["HBA1C", "LIPID"])          # merged (E-5)
    await owner_conn.execute(text("UPDATE orders SET result_text_due_at = now() - interval '1 minute' "
                                  "WHERE id = :o"), {"o": reported})
    assert (await sweep())["result_texts"] == 1
    r = await client.post(f"/api/v1/lab/orders/{reported}/reports/{first['id']}/withdraw",
                          json={"reason": "WRONG_FILE"}, headers=H(near))
    assert r.status_code == 200, r.text
    not_done, _ = await order(app, lab=near)
    await _lab(client, near, not_done, "accept", "sample-collected")
    for code in ("CBC", "HBA1C", "LIPID"):
        r = await client.post(f"/api/v1/lab/orders/{not_done}/tests/{code}/not-performed",
                              json={"reason": "SAMPLE_UNSUITABLE"}, headers=H(near))
        assert r.status_code == 200, r.text
    overdue, _ = await order(app, lab=near)
    await _lab(client, near, overdue, "accept", "sample-collected")
    await age(owner_conn, overdue, 169)
    assert (await sweep())["report_overdue"] == 1
    critical, _ = await order(app, lab=near)
    await _lab(client, near, critical, "accept", "sample-collected")
    await add_report(client, H(near), critical, ["CBC"], critical=True)
    # the decide-later refusal on an old order
    old, old_phone = await order(app, "ASK_PATIENT")
    await owner_conn.execute(text("UPDATE orders SET created_at = now() - interval '600 hours' WHERE id = :o"),
                             {"o": old})
    patient = await open_order(client, old_phone)
    r = await client.post("/api/v1/patient/order/decide-later", headers=patient)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ORDER_TOO_OLD_FOR_CODE", r.text
    pages.append(r.text)
    # a PAUSED family app (R-01, P5-21): a second app, suspended, its orders back with the patient
    paused_app = await family_app(make_member_key, owner_conn, "Family App – TEST ONLY")
    paused, _ = await order(paused_app, lab=near)
    waiting, _ = await order(paused_app, lab=near)
    _linked, paused_phone = await order(paused_app, "ASK_PATIENT")
    # Review round 1 (spec M-7): suspended through the operator's own route, as in real life.
    r = await client.post(f"/api/v1/admin/members/{paused_app.member_id}/suspend", json={"reason": "OPERATOR_REVIEW"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 200, r.text
    await _lab(client, near, paused, "decline", reason="NO_CAPACITY")
    await age(owner_conn, waiting, 25)
    assert (await sweep())["not_accepted"] == 1
    patient = await open_order(client, paused_phone)
    pages.append((await client.get("/api/v1/patient/order", headers=patient)).text)

    # the morning summary (review round 1, spec M-1): this app's held texts for one of its phones, summed up later
    from app.db import SessionLocal
    from app.messaging import ceiling
    from app.security import contacts
    held = contacts.protect_phone(phones[0])
    hf, ef = contacts.current_fingerprints()
    await owner_conn.execute(text(
        "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
        "enc_key_fp, held_on) VALUES (:s, :d, :e, :m, :h, :f, current_date - 2)"),
        {"s": app.member_id, "d": held.digest, "e": held.encrypted, "m": held.mask, "h": hf, "f": ef})
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_HOUR_IST", 0)
    async with SessionLocal() as s, s.begin():
        assert await ceiling.send_morning_summaries(s) == 1

    sent: list[tuple[str, str]] = []
    for phone in phones:
        sent += [(t, b) for t, b in await messages_to(phone) if t != "OTP"]
    templates = {t for t, _b in sent}
    for template, body in sent:
        for phrase in FORBIDDEN:
            assert phrase not in body, (template, body)
        if template in ORDERING:
            assert APP_TEXT in body, (template, body)
    for page in pages:
        for phrase in FORBIDDEN:
            assert phrase not in page, page
    assert '"ordered_through":"Family App - TEST ONLY"' in pages[0]
    assert "contact the app you ordered through" in pages[-1]
    assert templates == DRIVEN, (templates ^ DRIVEN)


#: Every patient template the family paths above drive (the coverage test below keeps it complete).
DRIVEN = {"ORDER_LINK", "ORDER_CODE", "ORDER_REMINDER", "ORDER_EXPIRED", "ORDER_CHOOSE_AGAIN", "ORDER_STALLED",
          "ORDER_RECOLLECTION", "ORDER_CANCELLED", "ORDER_SENT", "ORDER_PAUSED", "RESULT_READY", "RESULT_CORRECTED",
          "RESULT_UPDATED", "RESULT_WITHDRAWN", "RESULT_NOT_PERFORMED", "RESULT_OVERDUE", "CRITICAL_RESULT_PATIENT",
          "PHONE_DAILY_SUMMARY"}


def test_every_patient_template_is_covered():
    """A new patient template added to ``message_patient`` / ``issue_code`` / ``notify_family`` without a family check
    fails here (Review Focus 4)."""
    from app.messaging import ceiling
    from app.orders import service
    from app.results import critical
    used = set()
    for fn in (service.message_patient, service.issue_code, critical.notify_family, ceiling.send_morning_summaries):
        used |= set(re.findall(r"MessageTemplate\.([A-Z_]+)", inspect.getsource(fn)))
    assert used == DRIVEN, used ^ DRIVEN


def test_unsafe_app_name_falls_back():
    from app.members.models import Member
    from app.messaging import templates
    from app.orders.family import app_display
    assert app_display(Member(legal_name="Call 98765 43210")) == "your health app"
    assert app_display(Member(legal_name="Family App – TEST ONLY")) == "Family App - TEST ONLY"
    o = templates.Orderer(app="your health app")
    assert templates.order_link_choose(o, "https://x/o#t") == (
        "Your lab order through your health app is ready. Open this link to choose a lab near you: https://x/o#t")
    clinic = templates.Orderer(doctor="Dr. Rao")
    assert templates.order_link_choose(clinic, "u") == "Dr. Rao has ordered lab tests for you. Open this link to " \
        "choose a lab near you: u"
    assert templates.ordered_by(clinic) == "Dr. Rao" and templates.ask_about(clinic) == "your clinic"
    assert templates.ordered_by(o) == "your health app" and templates.ask_about(o) == "the app you ordered through"
