"""Plan 05 task 1: which catalogue tests a family may order without a doctor (P5-2, OD-1). Seed v4 (review round 1,
ruling G-4): pregnancy tests and PSA are SELF_ONLY."""

import json

import pytest
from sqlalchemy import text

from tests.catalogue_helpers import H, load_seed

NOT_ALLOWED = {"HIV_SCREEN", "HBSAG", "HCV_AB", "PT", "INR", "PT_INR", "MALARIA_AG", "DENGUE_NS1", "DENGUE_IGM",
               "WIDAL", "URINE_CS", "STOOL_RE", "AMYLASE", "LIPASE", "PERIPHERAL_SMEAR"}
SELF_ONLY = {"BHCG", "URINE_PREG", "PSA"}
RANK = {"ALLOWED": 0, "ADULTS_ONLY": 1, "SELF_ONLY": 2, "NOT_ALLOWED": 3}


async def _rules(owner_conn) -> dict[str, str]:
    rows = (await owner_conn.execute(text("SELECT code, family_rule::text FROM catalogue_tests"))).all()
    return dict(rows)


async def test_seed_v4_family_rules(owner_conn):
    result = await load_seed()
    assert result["seed_version"] == 4
    rules = await _rules(owner_conn)
    assert len(rules) == 72
    assert {c for c, r in rules.items() if r == "NOT_ALLOWED"} == NOT_ALLOWED
    assert {c for c, r in rules.items() if r == "SELF_ONLY"} == SELF_ONLY
    assert {c for c, r in rules.items() if r == "ADULTS_ONLY"} == set()
    assert {c for c, r in rules.items() if r == "ALLOWED"} == set(rules) - NOT_ALLOWED - SELF_ONLY


async def test_a_panel_is_never_looser_than_its_components(owner_conn, tmp_path):
    from app.catalogue.seed import SEED_FILE, SeedError, read_seed
    await load_seed()
    rules = await _rules(owner_conn)
    pairs = (await owner_conn.execute(text(
        "SELECT p.code, c.code FROM catalogue_panel_items i JOIN catalogue_tests p ON p.id = i.panel_id "
        "JOIN catalogue_tests c ON c.id = i.test_id"))).all()
    assert pairs
    for panel, component in pairs:
        assert RANK[rules[panel]] >= RANK[rules[component]], (panel, component)
    # A seed file whose panel is looser than a component is refused before anything is written.
    doc = json.loads(SEED_FILE.read_text())
    for t in doc["tests"]:
        if t["code"] == "PT_INR":
            t["family_rule"] = "ALLOWED"
    bad = tmp_path / "loose.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(SeedError, match="PT_INR"):
        read_seed(bad)
    # A seed entry without a rule is refused too (no silent default for a SEED entry).
    doc = json.loads(SEED_FILE.read_text())
    del doc["tests"][0]["family_rule"]
    missing = tmp_path / "missing.json"
    missing.write_text(json.dumps(doc))
    with pytest.raises(SeedError, match="family_rule"):
        read_seed(missing)


async def test_operator_entries_default_to_not_allowed(owner_conn, client, operator_key):
    await owner_conn.execute(text(
        "INSERT INTO catalogue_tests (code, name, specimen, source, created_by) "
        "VALUES ('RAWROW', 'Raw row', 'SERUM', 'OPERATOR', 'ops:test')"))
    assert (await owner_conn.execute(text(
        "SELECT family_rule::text FROM catalogue_tests WHERE code = 'RAWROW'"))).scalar_one() == "NOT_ALLOWED"
    r = await client.post("/api/v1/admin/catalogue/tests",
                          json={"code": "TRYPSIN", "name": "Trypsin", "specimen": "SERUM"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    assert r.status_code == 201, r.text
    assert r.json()["family_rule"] == "NOT_ALLOWED"


async def test_seed_reload_updates_rule_of_seed_entries_only(owner_conn):
    await load_seed()
    await owner_conn.execute(text(
        "INSERT INTO catalogue_tests (code, name, specimen, source, created_by, family_rule) "
        "VALUES ('OPTEST', 'Operator test', 'SERUM', 'OPERATOR', 'ops:test', 'ALLOWED')"))
    await owner_conn.execute(text("UPDATE catalogue_tests SET family_rule = 'ALLOWED' WHERE code = 'HIV_SCREEN'"))
    result = await load_seed()
    assert result["updated"] == 1
    rules = await _rules(owner_conn)
    assert rules["HIV_SCREEN"] == "NOT_ALLOWED"   # the seed entry is corrected back
    assert rules["OPTEST"] == "ALLOWED"           # the operator entry is never touched


async def test_check_family_tests(owner_conn):
    from sqlalchemy import select

    from app.catalogue.family import check_family_tests
    from app.catalogue.models import CatalogueTest
    from app.db import SessionLocal
    from app.errors import ApiError
    await load_seed()
    async with SessionLocal() as s:
        by_code = {t.code: t for t in (await s.execute(select(CatalogueTest))).scalars()}
    with pytest.raises(ApiError) as e:
        check_family_tests([by_code["CBC"], by_code["HIV_SCREEN"], by_code["PT"]], minor=False, self_order=True)
    assert (e.value.status_code, e.value.code, e.value.field) == (422, "TEST_NEEDS_A_DOCTOR", "tests")
    assert "HIV_SCREEN" in e.value.message and "PT" in e.value.message and "CBC" not in e.value.message
    with pytest.raises(ApiError) as e:
        check_family_tests([by_code["URINE_PREG"], by_code["CBC"]], minor=True, self_order=False)
    assert (e.value.status_code, e.value.code) == (422, "TEST_ONLY_FOR_SELF")
    assert "URINE_PREG" in e.value.message
    with pytest.raises(ApiError) as e:
        check_family_tests([by_code["PSA"]], minor=False, self_order=False)       # an adult relative: not either
    assert e.value.code == "TEST_ONLY_FOR_SELF"
    check_family_tests([by_code["URINE_PREG"], by_code["CBC"]], minor=False, self_order=True)  # the holder may
    check_family_tests([by_code["CBC"], by_code["LIPID"]], minor=True, self_order=False)
    by_code["CBC"].family_rule = by_code["URINE_PREG"].family_rule.__class__("ADULTS_ONLY")     # the class still works
    with pytest.raises(ApiError) as e:
        check_family_tests([by_code["CBC"]], minor=True, self_order=False)
    assert e.value.code == "TEST_NOT_FOR_MINORS"


async def test_catalogue_output_shows_family_rule(client, make_member_key):
    await load_seed()
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    items = (await client.get("/api/v1/catalogue/tests", headers=H(lab))).json()["items"]
    rules = {t["code"]: t["family_rule"] for t in items}
    assert rules["HIV_SCREEN"] == "NOT_ALLOWED" and rules["PSA"] == "SELF_ONLY" and rules["CBC"] == "ALLOWED"
    one = (await client.get("/api/v1/catalogue/tests/BHCG", headers=H(lab))).json()
    assert one["family_rule"] == "SELF_ONLY"
