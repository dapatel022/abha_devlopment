"""Plan 03 task 2: which catalogue tests a lab offers, at what price (integer paise), mapped to its own codes."""

import pytest
from sqlalchemy import select, text

from tests.catalogue_helpers import OP, H, load_seed, price, receivable_lab
from tests.test_people import B, make_user, sign_in


async def test_lab_sets_and_reads_prices(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    body = await price(client, lab, "CBC", 35_000, lab_code="H-001")
    assert body == {**body, "code": "CBC", "price_paise": 35_000, "price_rupees": "350.00", "lab_code": "H-001",
                    "active": True, "test_retired": False, "is_panel": True}
    await price(client, lab, "HBA1C", 45_050)
    listed = (await client.get("/api/v1/members/me/tests", headers=H(lab))).json()
    assert [(i["code"], i["price_paise"], i["price_rupees"]) for i in listed["items"]] == [
        ("CBC", 35_000, "350.00"), ("HBA1C", 45_050, "450.50")]
    assert listed["total"] == 2
    stored = (await owner_conn.execute(text(
        "SELECT t.code, o.price_paise, o.lab_code FROM lab_test_offers o JOIN catalogue_tests t ON t.id = o.test_id "
        "WHERE o.lab_member_id = :m ORDER BY t.code"), {"m": lab.member_id})).all()
    assert [tuple(r) for r in stored] == [("CBC", 35_000, "H-001"), ("HBA1C", 45_050, None)]
    audits = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'lab_tests.updated' ORDER BY occurred_at"))).scalars().all()
    assert audits[0] == {"created": 1, "updated": 0, "withdrawn": 0, "reinstated": 0}


@pytest.mark.parametrize("bad", [350.5, "35000", 0, -100, 10_000_001, True, None])
async def test_prices_are_integer_paise(client, make_member_key, owner_conn, bad):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    r = await client.put("/api/v1/members/me/tests/CBC", json={"price_paise": bad}, headers=H(lab))
    assert r.status_code == 422, r.text
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_test_offers"))).scalar_one() == 0


async def test_bulk_upsert_maps_lab_codes(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    items = [{"code": "CBC", "price_paise": 30_000, "lab_code": "L/CBC"},
             {"code": "LIPID", "price_paise": 60_000, "lab_code": "L/LIP"},
             {"code": "TSH", "price_paise": 25_000}]
    h = {**H(lab), "Idempotency-Key": "bulk-0000001"}
    r = await client.post("/api/v1/members/me/tests/bulk", json={"items": items}, headers=h)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in ("created", "updated", "withdrawn", "reinstated")} == {
        "created": 3, "updated": 0, "withdrawn": 0, "reinstated": 0}
    replay = await client.post("/api/v1/members/me/tests/bulk", json={"items": items}, headers=h)
    assert replay.status_code == 200 and replay.json() == r.json()
    items[0]["price_paise"] = 32_000
    again = (await client.post("/api/v1/members/me/tests/bulk", json={"items": items}, headers=H(lab))).json()
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 1, 2)
    by_code = (await client.get("/api/v1/members/me/tests?lab_code=L/LIP", headers=H(lab))).json()
    assert [i["code"] for i in by_code["items"]] == ["LIPID"]


async def test_bulk_is_all_or_nothing(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    unknown = await client.post("/api/v1/members/me/tests/bulk", json={"items": [
        {"code": "CBC", "price_paise": 30_000}, {"code": "NOPE", "price_paise": 100}]}, headers=H(lab))
    assert unknown.status_code == 422 and unknown.json()["detail"]["code"] == "TEST_UNKNOWN"
    duplicate = await client.post("/api/v1/members/me/tests/bulk", json={"items": [
        {"code": "CBC", "price_paise": 30_000}, {"code": "CBC", "price_paise": 100}]}, headers=H(lab))
    assert duplicate.status_code == 422 and duplicate.json()["detail"]["code"] == "DUPLICATE_CODE"
    same_lab_code = await client.post("/api/v1/members/me/tests/bulk", json={"items": [
        {"code": "CBC", "price_paise": 30_000, "lab_code": "X"}, {"code": "TSH", "price_paise": 100, "lab_code": "X"}]},
        headers=H(lab))
    assert same_lab_code.status_code == 409 and same_lab_code.json()["detail"]["code"] == "LAB_CODE_TAKEN"
    too_many = await client.post("/api/v1/members/me/tests/bulk", json={"items": [
        {"code": "CBC", "price_paise": 1}] * 501}, headers=H(lab))
    assert too_many.status_code == 422
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_test_offers"))).scalar_one() == 0


async def test_bulk_withdraw_missing_and_reinstate(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    await price(client, lab, "CBC", 30_000)
    await price(client, lab, "TSH", 25_000)
    r = (await client.post("/api/v1/members/me/tests/bulk", json={
        "items": [{"code": "CBC", "price_paise": 30_000}], "withdraw_missing": True}, headers=H(lab))).json()
    assert (r["withdrawn"], r["unchanged"]) == (1, 1)
    listed = {i["code"]: i["active"] for i in (await client.get("/api/v1/members/me/tests", headers=H(lab))).json()[
        "items"]}
    assert listed == {"CBC": True, "TSH": False}
    single = await client.post("/api/v1/members/me/tests/CBC/withdraw", headers=H(lab))
    assert single.status_code == 200 and single.json()["active"] is False
    back = await price(client, lab, "TSH", 26_000)
    assert back["active"] is True and back["price_paise"] == 26_000
    # Rows are withdrawn, never deleted.
    assert (await owner_conn.execute(text("SELECT count(*) FROM lab_test_offers"))).scalar_one() == 2
    assert (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'lab_test_offers', 'DELETE')"))).scalar_one() is False


async def test_lab_codes_unique_per_lab(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    other = await receivable_lab(make_member_key, owner_conn, name="Other Lab – TEST ONLY")
    await price(client, lab, "CBC", 30_000, lab_code="C1")
    r = await client.put("/api/v1/members/me/tests/TSH", json={"price_paise": 100, "lab_code": "C1"}, headers=H(lab))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "LAB_CODE_TAKEN"
    await price(client, other, "TSH", 100, lab_code="C1")  # another lab may use the same code
    bad = await client.put("/api/v1/members/me/tests/TSH", json={"price_paise": 100, "lab_code": "has space"},
                           headers=H(lab))
    assert bad.status_code == 422


async def test_staff_cannot_change_prices(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    await make_user(lab.member_id, role="LAB_STAFF", phone="+919000050101")
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000050102", full_name="Admin Test")
    staff = (await sign_in(client, "9000050101", "+919000050101"))["session_token"]
    admin = (await sign_in(client, "9000050102", "+919000050102"))["session_token"]
    r = await client.put("/api/v1/members/me/tests/CBC", json={"price_paise": 100}, headers=B(staff))
    assert r.status_code == 403
    for path in ("/api/v1/members/me/tests/bulk",):
        assert (await client.post(path, json={"items": [{"code": "CBC", "price_paise": 1}]},
                                  headers=B(staff))).status_code == 403
    assert (await client.put("/api/v1/members/me/tests/CBC", json={"price_paise": 100},
                             headers=B(admin))).status_code == 200
    assert (await client.post("/api/v1/members/me/tests/CBC/withdraw", headers=B(staff))).status_code == 403
    assert (await client.get("/api/v1/members/me/tests", headers=B(staff))).status_code == 200


async def test_only_labs_have_tests(client, make_member_key, owner_conn, operator_key):
    await load_seed()
    clinic = await make_member_key("CLINIC", "Clinic – TEST ONLY")
    r = await client.put("/api/v1/members/me/tests/CBC", json={"price_paise": 100}, headers=H(clinic))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "LAB_ONLY"
    assert (await client.get("/api/v1/members/me/tests", headers=H(clinic))).status_code == 403
    assert (await client.get("/api/v1/members/me/tests", headers=OP(operator_key))).status_code == 403


async def test_retired_test_cannot_be_priced_and_stops_counting(client, make_member_key, owner_conn, operator_key):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    await price(client, lab, "ESR", 10_000)
    await client.post("/api/v1/admin/catalogue/tests/ESR/retire", headers=OP(operator_key))
    r = await client.put("/api/v1/members/me/tests/ESR", json={"price_paise": 100}, headers=H(lab))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "TEST_RETIRED"
    listed = (await client.get("/api/v1/members/me/tests", headers=H(lab))).json()["items"]
    assert listed[0]["test_retired"] is True
    elig = (await client.get("/api/v1/members/me/eligibility", headers=H(lab))).json()
    assert elig["can_receive_orders"] is False and "NO_PRICED_TESTS" in elig["reasons"]
    assert (await client.put("/api/v1/members/me/tests/NOPE", json={"price_paise": 1},
                             headers=H(lab))).status_code == 404


async def _receivable_ids():
    from app.db import SessionLocal
    from app.members.eligibility import lab_can_receive_clause
    from app.members.models import Member
    async with SessionLocal() as s:
        return set((await s.execute(select(Member.id).where(lab_can_receive_clause()))).scalars())


async def test_no_priced_tests_means_not_receivable(client, make_member_key, owner_conn):
    await load_seed()
    lab = await receivable_lab(make_member_key, owner_conn)
    elig = (await client.get("/api/v1/members/me/eligibility", headers=H(lab))).json()
    assert elig == {"can_receive_orders": False, "can_send_orders": None, "reasons": ["NO_PRICED_TESTS"]}
    assert lab.member_id not in await _receivable_ids()
    await price(client, lab, "CBC", 30_000)
    assert (await client.get("/api/v1/members/me/eligibility", headers=H(lab))).json()["can_receive_orders"] is True
    assert lab.member_id in await _receivable_ids()
    await client.post("/api/v1/members/me/tests/CBC/withdraw", headers=H(lab))
    assert lab.member_id not in await _receivable_ids()


async def test_python_and_sql_can_receive_agree_on_priced_tests(client, make_member_key, owner_conn):
    from app.db import SessionLocal
    from app.members.eligibility import lab_can_receive, priced_test_count
    from app.members.models import Member
    await load_seed()
    with_prices = await receivable_lab(make_member_key, owner_conn, name="Priced – TEST ONLY")
    await price(client, with_prices, "CBC", 30_000)
    without = await receivable_lab(make_member_key, owner_conn, name="Unpriced – TEST ONLY")
    sql_ids = await _receivable_ids()
    async with SessionLocal() as s:
        python_ids = set()
        for m in (await s.execute(select(Member))).scalars():
            if lab_can_receive(m, priced_tests=await priced_test_count(s, m.id)).ok:
                python_ids.add(m.id)
    assert sql_ids == python_ids == {with_prices.member_id}
    assert without.member_id not in sql_ids


async def test_suspended_and_pending_labs_maintain_their_own_tests(client, make_member_key, owner_conn):
    await load_seed()
    suspended = await receivable_lab(make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' "
                                  "WHERE id = :i"), {"i": suspended.member_id})
    await price(client, suspended, "CBC", 30_000)  # R-01: its own catalogue stays readable and maintainable
    assert (await client.get("/api/v1/members/me/tests", headers=H(suspended))).json()["total"] == 1
    pending = await make_member_key("LAB", "Pending Lab – TEST ONLY")
    await price(client, pending, "CBC", 30_000)  # R-02: tests and prices are part of completing the profile


async def test_a_lab_sees_only_its_own_tests(client, make_member_key, owner_conn):
    await load_seed()
    a = await receivable_lab(make_member_key, owner_conn, name="A – TEST ONLY")
    b = await receivable_lab(make_member_key, owner_conn, name="B – TEST ONLY")
    await price(client, a, "CBC", 30_000)
    await price(client, b, "TSH", 25_000)
    assert [i["code"] for i in (await client.get("/api/v1/members/me/tests", headers=H(a))).json()["items"]] == ["CBC"]
    assert [i["code"] for i in (await client.get("/api/v1/members/me/tests", headers=H(b))).json()["items"]] == ["TSH"]
