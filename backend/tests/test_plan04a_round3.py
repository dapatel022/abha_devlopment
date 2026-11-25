"""Plan 04A review round 3 (final): every finding gets a test that failed before the fix (RED → GREEN)."""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.catalogue_helpers import OP
from tests.orders_helpers import B, H, body, count, key_headers, messages_to, place, staff_session, world
from tests.test_order_timers import age, sweep
from tests.test_patient_links import open_order
from tests.test_shortlist import add_doctor, doctor_session


def migration(name: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / "alembic/versions"
                                                  / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def suspend(owner_conn, member_id):
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :m"), {"m": member_id})


async def sent(client, w, phone, lab=None):
    return await place(client, key_headers(w.clinic), body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", lab or w.near,
                                                           phone=phone))


# =========================================================================== R3-1 needs_review clears
async def _review_ids(client, operator_key, flag: bool) -> set[str]:
    r = await client.get(f"/api/v1/admin/members?needs_review={'true' if flag else 'false'}", headers=OP(operator_key))
    return {m["id"] for m in r.json()["items"]}


async def test_r3_1_a_withdrawn_held_change_leaves_the_review_queue(client, make_member_key, owner_conn, operator_key):
    w = await world(client, make_member_key, owner_conn)
    before = (await client.get("/api/v1/members/me", headers=H(w.mid))).json()["nabl_number"]
    await client.patch("/api/v1/members/me", json={"nabl_number": "MC-5151"}, headers=H(w.mid))
    assert str(w.mid.member_id) in await _review_ids(client, operator_key, True)
    await client.patch("/api/v1/members/me", json={"nabl_number": before}, headers=H(w.mid))   # withdrawn
    stored = (await owner_conn.execute(text("SELECT pending_changes IS NULL FROM members WHERE id = :m"),
                                       {"m": w.mid.member_id})).scalar_one()
    assert stored is True                                                   # SQL NULL, not JSON 'null'
    assert str(w.mid.member_id) in await _review_ids(client, operator_key, False)


async def test_r3_1_an_approved_held_change_leaves_the_review_queue(client, make_member_key, owner_conn, operator_key):
    from tests.test_verification_eligibility import decide
    w = await world(client, make_member_key, owner_conn)
    await client.patch("/api/v1/members/me", json={"hfr_id": "IN2710000077"}, headers=H(w.far))
    evidence = (await client.post(f"/api/v1/admin/members/{w.far.member_id}/evidence", json={
        "kind": "OTHER", "document_name": "x.pdf", "content_type": "application/pdf", "size_bytes": 10},
        headers=OP(operator_key))).json()
    assert (await decide(client, operator_key, w.far.member_id, evidence_ids=[evidence["id"]])).status_code == 200
    assert str(w.far.member_id) in await _review_ids(client, operator_key, False)


def test_r3_1_nullable_json_columns_store_none_as_sql_null():
    from app.audit.models import AuditEvent  # noqa: F401 — registers every model
    from app.db import Base
    nullable_json = [(t.name, c.name, c.type) for t in Base.metadata.tables.values() for c in t.columns
                     if c.nullable and type(c.type).__name__ in ("JSONB", "JSON")]
    assert nullable_json, "expected nullable JSON columns"
    assert all(getattr(kind, "none_as_null", False) for _t, _c, kind in nullable_json), nullable_json


# =========================================================================== R3-2 identifier guard, adjacent numbers
AAD = "234567890124"
DEV = str.maketrans("0123456789", "०१२३४५६७८९")
MUST_REFUSE = [
    "mob 98765-43210/98765-43211", "98765-43210 98765-43211", "Hb 12 9876 543 210", "age 45 2345 6789 0124",
    "Bed 4 2345 6789 0124", "9876 543 210 1", "98765 - 43210", "9876–543210",
    AAD, f"{AAD[:4]} {AAD[4:8]} {AAD[8:]}", f"{AAD[:4]}-{AAD[4:8]}.{AAD[8:]}", f"{AAD[:4]}/{AAD[4:8]} {AAD[8:]}",
    f"{AAD[:3]}-{AAD[3:6]} {AAD[6:9]}.{AAD[9:]}", f"{AAD[:4]} {AAD[4:8]} {AAD[8:]}".translate(DEV),
    AAD[:6].translate(DEV) + AAD[6:], f"UID{AAD}", f"aadhaar:{AAD}", f"{AAD[:2]} {AAD[2:6]} {AAD[6:]}",
    f"{AAD[:6]} {AAD[6:]}", f"{AAD[:4]}–{AAD[4:8]}–{AAD[8:]}", f"{AAD[:4]},{AAD[4:8]},{AAD[8:]}",
    f"{AAD[:4]}\t{AAD[4:8]}\t{AAD[8:]}", f"{AAD[:4]}_{AAD[4:8]}_{AAD[8:]}", f"{AAD[:4]}−{AAD[4:8]}—{AAD[8:]}",
    "mob:9876543210", "mob: 9876543210", "mob:+91-9876543210", "९८७६५४३२१०", "98765४३२१०", "9876 543 210",
    "+91 98765 43210", "ph: 98765 43210", "Phone. 98765-43210", "mob 98765–43210", "987,654,3210",
    "9876\t543\t210", "98765\n43210 call", "9876_543_210", "(987) 654-3210", "(98765) 43210", "0 98765 43210",
    "9 8-7 6 5 4 3 2 1 0", "⁹⁸⁷⁶⁵⁴³²¹⁰", "⑨⑧⑦⑥⑤④③②①⓪", "𝟗𝟖𝟕𝟔𝟓𝟒𝟑𝟐𝟏𝟎", "+9198765 43210",
    "WhatsApp 98765 43210", "wa 98765 43210",
]
MUST_PASS = [
    "HbA1c 6.5, FBS 126, 9876 units", "BP 120/80 pulse 72", "on 12-06-2026 at 10:30", "Report 234567890123",
    "Platelets 150000 to 450000", "Plt 85000 90000", "count 7000000000", "2019-2024 2020-2025", "TSH 6.12345 67890",
    "WBC 7.8 x10^9/L, RBC 4.5", "Insulin 10 U bd, 8/12/2026", "E11.9, I10, N18.3", "FBS 98 PPBS 140 RBS 160 HbA1c 5.9",
    "TC 180 / TG 150 / HDL 45 / LDL 105 / VLDL 30", "10:30-11:45 on 25.11.2026", "ref 87654321", "Plt 1,50,000",
    "Vit D 18.6 ng/mL B12 210 pg/mL", "रक्त जाँच 6.5", "9.876543210", "Platelets 75000-80000",
    "TLC 65000 70000 trend", "Plt 85000 - 90000", "Hb 9.8 7.6 8.9 9.1 6.5", "WBC 6500-11000",
    "Dose 75000 IU weekly then 60000 IU", "Previous report no. 100200300400",
]


@pytest.mark.parametrize("value", MUST_REFUSE)
def test_r3_2_identifier_guard_refuses(value):
    from app.errors import ApiError
    from app.orders.service import refuse_identifiers_in_text
    with pytest.raises(ApiError) as caught:
        refuse_identifiers_in_text(value, "note")
    assert caught.value.code == "IDENTIFIER_IN_TEXT"


@pytest.mark.parametrize("value", MUST_PASS)
def test_r3_2_identifier_guard_lets_clinical_numbers_pass(value):
    from app.orders.service import refuse_identifiers_in_text
    refuse_identifiers_in_text(value, "note")


def test_r3_2_the_guard_stays_linear():
    import contextlib
    import time

    from app.errors import ApiError
    from app.orders.service import refuse_identifiers_in_text
    hostile = " ".join(["12"] * 20000)
    started = time.perf_counter()
    with contextlib.suppress(ApiError):
        refuse_identifiers_in_text(hostile, "note")
    assert time.perf_counter() - started < 1.0


# =========================================================================== minors
async def test_r3_m_doctors_see_colleagues_orders_but_act_only_on_their_own(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    _mine, doctor = await doctor_session(client, owner_conn, w.clinic.member_id, "9000078101", registration="KA/R3/1")
    other = await add_doctor(owner_conn, w.clinic.member_id, registration="KA/R3/2")
    staff = await staff_session(client, w.clinic.member_id)
    theirs = await place(client, B(staff), body(other, phone="+919812300701"))
    await client.put("/api/v1/members/me/order-visibility", json={"doctors_see_all_clinic_orders": True},
                     headers=H(w.clinic))
    assert (await client.get(f"/api/v1/orders/{theirs['id']}", headers=B(doctor))).status_code == 200
    assert (await client.post(f"/api/v1/orders/{theirs['id']}/cancel", json={}, headers=B(doctor))).status_code == 404
    assert (await client.post(f"/api/v1/orders/{theirs['id']}/resend-link", headers=B(doctor))).status_code == 404
    assert (await client.post(f"/api/v1/orders/{theirs['id']}/resend-link", headers=B(staff))).status_code == 202


async def test_r3_m_link_texts_per_phone_are_capped_across_orders(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "PATIENT_LINKS_PER_PHONE_PER_DAY", 3)
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300702"
    first = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    assert (await client.post(f"/api/v1/orders/{first['id']}/resend-link", headers=key_headers(w.clinic))
            ).status_code == 202
    r = await client.post(f"/api/v1/orders/{first['id']}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "TOO_MANY_LINKS"


async def test_r3_m_no_link_resend_while_the_sender_cannot_send(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300703"))
    await suspend(owner_conn, w.clinic.member_id)
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SENDER_NOT_SENDABLE"


async def test_r3_m_a_successful_retry_clears_the_timer_failed_flag(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300704"))
    await age(owner_conn, o["id"], 25)
    await owner_conn.execute(text("UPDATE orders SET timer_failures = 5, attention = 'TIMER_FAILED', "
                                  "timer_failed_at = now() - interval '2 hours' WHERE id = :o"), {"o": o["id"]})
    await suspend(owner_conn, w.clinic.member_id)                       # the held-back reminder path
    await sweep()
    row = (await owner_conn.execute(text("SELECT timer_failures, attention, timer_failed_at FROM orders "
                                         "WHERE id = :o"), {"o": o["id"]})).one()
    assert tuple(row) == (0, None, None)


async def test_r3_m_a_paused_clinics_sent_order_gets_fitting_words(client, make_member_key, owner_conn):
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300705"
    o = await sent(client, w, phone)
    await suspend(owner_conn, w.clinic.member_id)
    await age(owner_conn, o["id"], 25)
    assert (await sweep())["not_accepted"] == 1
    template, words = (await messages_to(phone))[-1]
    assert template == "ORDER_PAUSED" and "has not accepted" in words and "contact your clinic" in words.lower()
    assert "can't be sent right now" not in words


async def test_r3_m_the_lab_suspension_path_says_the_lab_cannot_take_it(client, make_member_key, owner_conn):
    import app.outbox.handlers  # noqa: F401
    from app.outbox.worker import run_once
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300706"
    await sent(client, w, phone)
    await suspend(owner_conn, w.clinic.member_id)
    from app.db import SessionLocal
    from app.members.models import Member
    from app.orders.lab import announce_unavailable
    await suspend(owner_conn, w.near.member_id)
    async with SessionLocal() as s:
        await announce_unavailable(s, await s.get(Member, w.near.member_id))
        await s.commit()
    while await run_once():
        pass
    template, words = (await messages_to(phone))[-1]
    assert template == "ORDER_PAUSED" and "can't take" in words and "can't be sent right now" not in words


async def test_r3_m_the_recollection_count_starts_again_at_a_new_lab(client, make_member_key, owner_conn,
                                                                     monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ORDER_MAX_RECOLLECTIONS", 1)
    w = await world(client, make_member_key, owner_conn)
    phone = "+919812300707"
    o = await sent(client, w, phone)
    for s in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{s}", headers=H(w.near))
    assert (await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed", json={"reason": "OTHER"},
                              headers=H(w.near))).status_code == 200
    await client.post(f"/api/v1/lab/orders/{o['id']}/release", json={"reason": "NO_CAPACITY"}, headers=H(w.near))
    patient = await open_order(client, phone)
    await client.post("/api/v1/patient/order/choose", json={"lab_id": str(w.mid.member_id)}, headers=patient)
    for s in ("accept", "sample-collected"):
        await client.post(f"/api/v1/lab/orders/{o['id']}/{s}", headers=H(w.mid))
    r = await client.post(f"/api/v1/lab/orders/{o['id']}/recollection-needed", json={"reason": "OTHER"},
                          headers=H(w.mid))
    assert r.status_code == 200, r.text


async def test_r3_m_migration_0035_repairs_old_rows(client, make_member_key, owner_conn):
    """Pre-0034 poisoned orders get a retry time; orders cancelled before the lab accepted lose the lab; JSON 'null'
    becomes SQL NULL."""
    mig = migration("0035_plan04a_round3")
    w = await world(client, make_member_key, owner_conn)
    poisoned = await place(client, key_headers(w.clinic), body(w.doctor_id, phone="+919812300708"))
    never = await sent(client, w, "+919812300709")
    kept = await sent(client, w, "+919812300710", lab=w.mid)
    await client.post(f"/api/v1/lab/orders/{kept['id']}/accept", headers=H(w.mid))
    for o in (never, kept):
        await client.post(f"/api/v1/orders/{o['id']}/cancel", json={}, headers=key_headers(w.clinic))
    # the shapes old rows could have
    await owner_conn.execute(text("UPDATE orders SET timer_failures = 5, timer_failed_at = NULL WHERE id = :o"),
                             {"o": poisoned["id"]})
    await owner_conn.execute(text(
        "UPDATE orders o SET lab_member_id = s.lab_member_id, current_send_id = s.id FROM order_sends s "
        "WHERE s.order_id = o.id AND o.id = :o"), {"o": never["id"]})
    await owner_conn.execute(text("UPDATE members SET pending_changes = 'null'::jsonb WHERE id = :m"),
                             {"m": w.far.member_id})
    for sql in mig.REPAIR:
        await owner_conn.execute(text(sql))
    assert (await owner_conn.execute(text("SELECT timer_failed_at IS NOT NULL FROM orders WHERE id = :o"),
                                     {"o": poisoned["id"]})).scalar_one() is True
    rows = dict((await owner_conn.execute(text("SELECT id::text, lab_member_id FROM orders WHERE id IN (:a, :b)"),
                                          {"a": never["id"], "b": kept["id"]})).all())
    assert rows == {never["id"]: None, kept["id"]: w.mid.member_id}
    assert await count(owner_conn, "SELECT count(*) FROM members WHERE jsonb_typeof(pending_changes) = 'null'") == 0
