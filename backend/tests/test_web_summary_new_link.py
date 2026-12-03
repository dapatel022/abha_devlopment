"""Plan WEB task B1d (gated by OD-W3 and DLT): the morning summary names the new-link page ("Lost your link? Open
<web>/o/new …") ONLY for an order the patient's own ``find`` would serve in its state at summary time — every summary
kind followed through ``find`` (DONT-DO #70). Off by default (``PHONE_SUMMARY_NEW_LINK_LINE``). Each test names the
mutation it kills."""

from __future__ import annotations

import uuid

from sqlalchemy import text

from tests.orders_helpers import body, key_headers, place, world
from tests.results_helpers import H, add_report
from tests.test_web_self_link_base import new_link_texts
from tests.test_web_self_link_find import find, ref_of

SENTENCE = "Lost your link? Open http://localhost:5173/o/new and enter this phone number and the order reference."


async def summary_line(order_id: str) -> str:
    from app.db import SessionLocal
    from app.orders.service import summary_lines
    async with SessionLocal() as s:
        lines, more = await summary_lines(s, [uuid.UUID(order_id)])
    assert more is None and len(lines) == 1
    return lines[0]


async def orders_in_every_kind(client, make_member_key, owner_conn) -> dict:
    """One order per summary kind (each on its own phone): {kind: (order_id, phone)}."""
    from tests.test_lab_list import approved_clinic
    from tests.test_shortlist import add_doctor
    w = await world(client, make_member_key, owner_conn)
    out = {}

    async def at_lab(kind, phone, steps, reports=()):
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                            phone=phone))
        for step in steps:
            assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(w.near))).status_code == 200
        for tests in reports:
            await add_report(client, H(w.near), o["id"], tests)
        out[kind] = (o["id"], phone)

    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812370001"))
    out["choose"] = (o["id"], "+919812370001")
    await at_lab("not_accepted", "+919812370002", ())
    await at_lab("accepted", "+919812370003", ("accept",))
    await at_lab("testing", "+919812370004", ("accept", "sample-collected", "in-testing"))
    await at_lab("results_partial", "+919812370005", ("accept", "sample-collected"), (["CBC"],))
    await at_lab("results", "+919812370006", ("accept", "sample-collected"), (["CBC", "HBA1C", "LIPID"],))
    paused = await approved_clinic(make_member_key, owner_conn)
    doctor = await add_doctor(owner_conn, paused.member_id, registration="KA/PAUSE/1")
    o = await place(client, key_headers(paused), body(doctor, phone="+919812370007"))
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE id = "
                                  ":m"), {"m": paused.member_id})
    out["paused"] = (o["id"], "+919812370007")
    return out


async def test_each_summary_kind_followed_through_find(client, make_member_key, owner_conn, monkeypatch):
    """For every kind: an order whose line carries the sentence gets a link from ``find`` (phone + reference); an order
    without it gets nothing. *Kills:* a sentence promising a link ``find`` would not send (e.g. on every line)."""
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_NEW_LINK_LINE", True)
    orders = await orders_in_every_kind(client, make_member_key, owner_conn)
    carried = set()
    for kind, (order_id, phone) in orders.items():
        line = await summary_line(order_id)
        has = SENTENCE in line
        if has:
            carried.add(kind)
        assert len(await new_link_texts(phone)) == 0
        await find(client, phone, ref_of(order_id))
        assert len(await new_link_texts(phone)) == (1 if has else 0), (kind, line)
    assert carried == {"choose", "not_accepted", "results_partial", "results"}


async def test_summary_unchanged_while_the_switch_is_off(client, make_member_key, owner_conn):
    """Default OFF (OD-W3 and DLT first): no line names the page. *Kills:* the sentence added regardless."""
    from app.config import get_settings
    assert get_settings().PHONE_SUMMARY_NEW_LINK_LINE is False
    orders = await orders_in_every_kind(client, make_member_key, owner_conn)
    for order_id, _phone in orders.values():
        assert "/o/new" not in await summary_line(order_id)


async def test_summary_segments_measured(client, make_member_key, owner_conn, monkeypatch, capsys):
    """Owner note (DONT-DO #71): the SMS segments of a three-order summary without and with the sentence."""
    from app.config import get_settings
    from app.db import SessionLocal
    from app.messaging import templates
    from app.orders.service import summary_lines
    orders = await orders_in_every_kind(client, make_member_key, owner_conn)
    ids = [uuid.UUID(orders[k][0]) for k in ("choose", "not_accepted", "results_partial")]
    measured = []
    for on in (False, True):
        monkeypatch.setattr(get_settings(), "PHONE_SUMMARY_NEW_LINK_LINE", on)
        async with SessionLocal() as s:
            lines, more = await summary_lines(s, ids)
        measured.append(templates.sms_segments(templates.phone_daily_summary(lines, more=more)))
    with capsys.disabled():
        print(f"\nSUMMARY SEGMENTS (3 orders): off {measured[0]}, on {measured[1]}")
    assert measured[1][1] > measured[0][1]
