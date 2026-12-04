"""Plan WEB task B2 (J-4, family note §12 (a)): the patient's page says who ordered, whom to ask, how to get a new link
and — for a family order — on what basis it was placed, in the words the texts use (one source: ``templates``). The
page renders these fields AS SENT. Each test names the mutation it kills."""

from __future__ import annotations

from tests.family_helpers import family_body, family_world, place_family
from tests.orders_helpers import body, key_headers, place, world
from tests.test_patient_links import open_order

APP = "Family App - TEST ONLY"
NEW_FIELDS = ("ordered_by_text", "ask_about_text", "get_new_link_text", "for_adult_relative", "consent_basis_text")


async def page(client, phone: str) -> dict:
    patient = await open_order(client, phone)
    r = await client.get("/api/v1/patient/order", headers=patient)
    assert r.status_code == 200, r.text
    return r.json()


async def test_clinic_order_wording(client, make_member_key, owner_conn):
    phone = "+919812365001"
    w = await world(client, make_member_key, owner_conn)
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    mine = await page(client, phone)
    assert mine["ordered_by_text"] == "Ordered by Dr. Test Rao"
    assert mine["ask_about_text"] == "your clinic"
    assert mine["get_new_link_text"] == ('To get a new link, press "Text me a new link" on your order page, or ask your '
                                         'clinic for a new link.')
    assert mine["for_adult_relative"] is False and mine["consent_basis_text"] is None


async def test_account_holder_order_wording_names_the_app(client, make_member_key, owner_conn):
    phone = "+919812365011"
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=phone))
    mine = await page(client, phone)
    assert mine["ordered_by_text"] == f"Ordered through {APP}"
    assert mine["ask_about_text"] == "the app you ordered through"
    assert mine["get_new_link_text"] == (f'To get a new link, press "Text me a new link" on your order page, or open '
                                         f'{APP} to get a new link.')
    assert mine["for_adult_relative"] is False
    assert mine["consent_basis_text"] == f"You placed this order for yourself through {APP}."
    assert "doctor" not in str({k: mine[k] for k in NEW_FIELDS}).lower()


async def test_adult_relative_wording_never_says_the_app_you_ordered_through(client, make_member_key, owner_conn):
    """J-4: the person holding an adult relative's phone may have ordered nothing. *Kills:* the holder's wording on a
    relative's order (``orderer.relative`` ignored)."""
    phone = "+919812365021"
    f = await family_world(client, make_member_key, owner_conn)
    await place_family(client, f.app, family_body("ASK_PATIENT", phone=phone, ref="mother-1", relationship="PARENT",
                                                  basis="ADULT_PATIENT_AGREED", name="Kamla Family"))
    mine = await page(client, phone)
    words = " ".join(str(mine[k]) for k in NEW_FIELDS)
    assert "you ordered through" not in words and "open " + APP not in words and "for yourself" not in words
    assert mine["for_adult_relative"] is True
    assert mine["ordered_by_text"] == f"Ordered for you by a family member through {APP}"
    assert mine["ask_about_text"] == f"the family member who ordered this for you through {APP}"
    assert mine["get_new_link_text"].endswith(f"ask the family member who ordered this for you through {APP} for a new "
                                              "link.")


async def test_consent_basis_text_for_each_basis_and_none_for_clinic_orders(client, make_member_key, owner_conn):
    """Each of the four bases has its own fixed sentence (OD-W4); a clinic's order has none. *Kills:* one sentence for
    every basis, or a basis sentence on a clinic's order."""
    from app.messaging import templates
    from app.orders.states import ConsentBasis
    f = await family_world(client, make_member_key, owner_conn)
    cases = {
        "SELF": dict(),
        "PARENT_OR_GUARDIAN_OF_MINOR": dict(ref="child-1", relationship="CHILD", basis="PARENT_OR_GUARDIAN_OF_MINOR",
                                            age=8, name="Ravi Family", sex="MALE"),
        "ADULT_PATIENT_AGREED": dict(ref="mother-2", relationship="PARENT", basis="ADULT_PATIENT_AGREED"),
        "LAWFUL_GUARDIAN_OF_ADULT": dict(ref="uncle-1", relationship="OTHER_FAMILY", basis="LAWFUL_GUARDIAN_OF_ADULT"),
    }
    assert set(cases) == {b.value for b in ConsentBasis} == set(templates.CONSENT_BASIS_PLAIN)
    seen = set()
    for i, (basis, kw) in enumerate(cases.items()):
        phone = f"+91981236503{i}"
        await place_family(client, f.app, family_body("ASK_PATIENT", phone=phone, **kw))
        text = (await page(client, phone))["consent_basis_text"]
        assert text == templates.CONSENT_BASIS_PLAIN[basis].format(app=APP), (basis, text)
        seen.add(text)
    assert len(seen) == 4
    clinic_phone = "+919812365039"
    await place(client, key_headers(f.clinic), body(f.doctor_id, phone=clinic_phone))
    assert (await page(client, clinic_phone))["consent_basis_text"] is None


async def test_get_new_link_text_names_the_self_service_once_renew_exists(client, make_member_key, owner_conn):
    """The PAGE names the self-service button, and the route that button calls exists. *Kills:* the page sending people
    only to the clinic or the app. Web review round 2 (API2-10): the TEXTS no longer name it — their reader may have
    lost the link that opens that page (``test_web_r2_backend``)."""
    from app.main import create_app
    from app.messaging import templates
    from tests.abdm_helpers import all_routes
    paths = {(m, r.path) for r in all_routes(create_app()) for m in getattr(r, "methods", ()) or ()}
    assert ("POST", "/api/v1/patient-links/renew") in paths
    for o in (templates.Orderer(doctor="Dr. Rao"), templates.Orderer(app=APP),
              templates.Orderer(app=APP, relative=True)):
        for kind in ("choose", "not_accepted", "results"):
            line = templates.summary_line(kind, "ABCD-EFGH", o, "City Lab", live_link=False)
            assert '"Text me a new link"' not in line, (kind, line)
    phone = "+919812365041"
    w = await world(client, make_member_key, owner_conn)
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    assert '"Text me a new link"' in (await page(client, phone))["get_new_link_text"]
