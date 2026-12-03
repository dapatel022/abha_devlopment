"""Plan WEB task B9 (web review round 1: API-4, UX-7): the patient's results answer names every value's test (a panel
component's own catalogue name, never just its code) and says WHOSE results they are (first name + last initial, year
of birth or age band, the order's short reference). Each test names the mutation it kills."""

from __future__ import annotations

from tests.results_helpers import H, add_report, at_sample
from tests.test_patient_links import open_order


async def results(client, phone: str) -> dict:
    patient = await open_order(client, phone)
    r = await client.get("/api/v1/patient/order/results", headers=patient)
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_panel_component_value_carries_its_own_name(client, make_member_key, owner_conn):
    """A CBC reported by its components (HB, PLT): each value names its component. *Kills:* the name of the ordered
    panel, or the bare code."""
    phone = "+919812369201"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC"])
    page = await results(client, phone)
    values = page["reports"][0]["values"]
    assert {(v["test_code"], v["test_name"]) for v in values} == {("HB", "Haemoglobin"), ("PLT", "Platelet count")}
    assert page["test_names"] == {"CBC": "Complete blood count (CBC)", "HB": "Haemoglobin",
                                  "HBA1C": "HbA1c (glycated haemoglobin)", "LIPID": "Lipid profile",
                                  "PLT": "Platelet count"}
    assert all(v["comment"] is None for v in values)


async def test_the_header_says_whose_results_with_an_age_band(client, make_member_key, owner_conn):
    """An order with an AGE (42): "Meena T.", no year of birth, band 40-49, the order's reference — never the full last
    name. *Kills:* the full name, or no header."""
    phone = "+919812369211"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC"])
    page = await results(client, phone)
    head = order_id.replace("-", "")[:8].upper()
    assert page["patient"] == {"name": "Meena T.", "birth_year": None, "age_band": "40-49",
                               "short_ref": f"{head[:4]}-{head[4:]}"}
    assert "Meena Test" not in str(page)


async def test_the_header_gives_the_year_of_birth_when_known(client, make_member_key, owner_conn):
    phone = "+919812369221"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone,
                                  patient={"full_name": "Asha Devi Rao", "phone": phone, "birth_date": "1984-05-01",
                                           "sex": "FEMALE"})
    await add_report(client, H(w.near), order_id, ["CBC"])
    page = await results(client, phone)
    assert page["patient"]["name"] == "Asha R." and page["patient"]["birth_year"] == 1984
    assert page["patient"]["age_band"] is None


def test_short_names_and_bands():
    from app.results.service import age_band, short_display_name
    assert short_display_name("Meena") == "Meena"
    assert short_display_name("  Ravi   Kumar  Sharma ") == "Ravi S."
    assert short_display_name("मीना शर्मा") == "मीना श."
    assert [age_band(a) for a in (None, 0, 9, 10, 42, 99, 100, 120)] == [None, "0-9", "0-9", "10-19", "40-49",
                                                                          "90-99", "100+", "100+"]
