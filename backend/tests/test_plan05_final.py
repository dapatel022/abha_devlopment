"""Plan 05 final review (fresh whole-branch reviewer): the two Important findings, each watched failing first."""

from sqlalchemy import text

from tests.family_helpers import FAMILY_PHONE, fam_headers, family_body, family_world, place_family
from tests.orders_helpers import H, link_token, messages_to
from tests.results_helpers import add_report, correct
from tests.test_order_timers import sweep
from tests.test_patient_links import open_order
from tests.test_patient_results import ABHA


async def _at_sample(client, f, **patient):
    payload = family_body("CHOSEN_IN_APP", f.near)
    payload["patient"].update(patient)
    o = await place_family(client, f.app, payload)
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{o['id']}/{step}", headers=H(f.near))).status_code == 200
    return o["id"]


async def test_a_merged_correction_notice_is_never_held_by_the_phone_ceiling(client, make_member_key, owner_conn,
                                                                            monkeypatch):
    """Important 1: a correction inside the 10-minute merge window becomes the RESULT_UPDATED follow-up — on an order
    with no doctor the patient is its only reader, so it is ESSENTIAL (never held above the phone's ceiling)."""
    from app.config import get_settings
    f = await family_world(client, make_member_key, owner_conn)
    order_id = await _at_sample(client, f)
    first = await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])      # complete: texted
    monkeypatch.setattr(get_settings(), "PATIENT_TEXTS_PER_PHONE_PER_DAY", 0)
    await correct(client, H(f.near), order_id, first["id"], tests=["CBC", "HBA1C", "LIPID"])  # merged (E-5)
    await owner_conn.execute(text("UPDATE orders SET result_text_due_at = now() - interval '1 minute' WHERE id = :o"),
                             {"o": order_id})
    assert (await sweep())["result_texts"] == 1
    assert "RESULT_UPDATED" in [t for t, _b in await messages_to(FAMILY_PHONE)]


async def test_the_app_cannot_overturn_an_adult_patients_own_abha_answer(client, make_member_key, owner_conn):
    """Important 2 (product rule 8): on an order for an ADULT relative who agreed to it (ADULT_PATIENT_AGREED), once the
    patient answered the ABHA question through their own link + OTP, the app can no longer answer for them."""
    f = await family_world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": f.near.member_id})
    payload = family_body("CHOSEN_IN_APP", f.near, relationship="PARENT", basis="ADULT_PATIENT_AGREED", ref="parent-1")
    payload["patient"]["abha_number"] = ABHA
    order_id = (await place_family(client, f.app, payload))["id"]
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(f.near))).status_code == 200
    await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])
    url = f"/api/v1/orders/{order_id}/abha"
    assert (await client.post(url, json={"agree": True}, headers=fam_headers(f.app))).status_code == 200
    token = link_token([b for t, b in await messages_to(FAMILY_PHONE) if t == "RESULT_READY"][-1])
    patient = await open_order(client, FAMILY_PHONE, token=token)
    r = await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)
    assert r.status_code == 200 and r.json()["decision"] == "DECLINED"
    r = await client.post(url, json={"agree": True}, headers=fam_headers(f.app))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ABHA_PATIENT_DECIDED", r.text
    assert (await client.get(url, headers=fam_headers(f.app))).json()["decision"] == "DECLINED"
    # The patient may still change their own mind.
    r = await client.post("/api/v1/patient/order/abha", json={"agree": True}, headers=patient)
    assert r.status_code == 200 and r.json()["decision"] == "AGREED"


async def test_a_self_order_app_may_still_change_the_answer(client, make_member_key, owner_conn):
    """The rule above is only for an adult relative: the account holder ordering for themselves (SELF) answers in the
    app or the link — both are theirs, the latest wins."""
    f = await family_world(client, make_member_key, owner_conn)
    await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2910000001' WHERE id = :m"), {"m": f.near.member_id})
    order_id = await _at_sample(client, f, abha_number=ABHA)
    await add_report(client, H(f.near), order_id, ["CBC", "HBA1C", "LIPID"])
    token = link_token([b for t, b in await messages_to(FAMILY_PHONE) if t == "RESULT_READY"][-1])
    patient = await open_order(client, FAMILY_PHONE, token=token)
    assert (await client.post("/api/v1/patient/order/abha", json={"agree": False}, headers=patient)).status_code == 200
    r = await client.post(f"/api/v1/orders/{order_id}/abha", json={"agree": True}, headers=fam_headers(f.app))
    assert r.status_code == 200 and r.json()["decision"] == "AGREED"
