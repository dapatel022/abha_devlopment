"""Plan 03 task 1: the network test catalogue (design §6)."""

import json
from pathlib import Path

from sqlalchemy import text

from tests.test_people import B, make_user, sign_in

OP = lambda k: {"X-API-Key": k.raw, "X-Actor-Id": "ops:test"}  # noqa: E731
H = lambda k: {"X-API-Key": k.raw}  # noqa: E731
SEED = Path(__file__).resolve().parents[1] / "app" / "catalogue" / "data" / "catalogue_v2.json"

#: The verified set (LOINC 2.83 via tx.fhir.org, cross-checked on the NLM LOINC table, 2026-11-25 — plan 03 ledger).
#: Changing a code here without re-verifying it is exactly the mistake this test exists to stop.
VERIFIED_LOINC = {
    "HB": "718-7", "WBC": "6690-2", "PLT": "777-3", "RBC": "789-8", "HCT": "4544-3", "CBC": "57021-8",
    "ESR": "30341-2", "BLOOD_GROUP": "882-1", "PT": "5902-2", "INR": "6301-6", "PT_INR": "34528-0",
    "MALARIA_AG": "50687-3", "GLU_F": "1558-6", "GLU_PP": "1521-4", "GLU_R": "2345-7", "HBA1C": "4548-4",
    "CHOL": "2093-3", "HDL": "2085-9", "LDL_CALC": "13457-7", "TG": "2571-8", "VLDL_CALC": "13458-5",
    "LIPID": "24331-1", "BILI_T": "1975-2", "BILI_D": "1968-7", "ALT": "1742-6", "AST": "1920-8", "ALP": "6768-6",
    "GGT": "2324-2", "PROT_T": "2885-2", "ALB": "1751-7", "LFT": "24325-3", "UREA": "3091-6", "CREAT": "2160-0",
    "URIC": "3084-1", "NA": "2951-2", "K": "2823-3", "CL": "2075-0", "CA": "17861-6", "KFT": None,
    "ELECTROLYTES": None, "TSH": "3016-3", "T3": "3053-6", "T4": "3026-2", "FT3": "3051-0", "FT4": "3024-7",
    "THYROID": None, "VITD": "62292-8", "B12": "2132-9", "FOLATE": "2284-8", "FERRITIN": "2276-4", "IRON": "2498-4",
    "TIBC": "2500-7", "IRON_STUDIES": "50190-8", "CRP": "1988-5", "HSCRP": "30522-7", "RA": "11572-5",
    "PSA": "2857-1", "BHCG": "21198-7", "HBSAG": "5196-1", "HCV_AB": "13955-0", "HIV_SCREEN": "31201-7",
    "DENGUE_NS1": "91064-6", "URINE_RE": "24356-8", "URINE_CS": "630-4", "URINE_ACR": "14959-1",
    "URINE_PREG": "2106-3",
    # seed v2 (plan 03 review round 1)
    "AMYLASE": "1798-8", "LIPASE": "3040-3", "DENGUE_IGM": "25338-5", "WIDAL": None, "STOOL_RE": None,
    "PERIPHERAL_SMEAR": None,
}


async def load_seed():
    from app.audit.service import Actor
    from app.catalogue.seed import load_catalogue
    from app.db import SessionLocal
    async with SessionLocal() as s:
        result = await load_catalogue(s, Actor("CLI", "ops:test"))
        await s.commit()
        return result


def test_seed_file_loinc_codes_are_the_verified_set():
    doc = json.loads(SEED.read_text())
    assert {t["code"]: t["loinc_code"] for t in doc["tests"]} == VERIFIED_LOINC
    for t in doc["tests"]:
        # Provenance: every code carries the long common name it was verified against.
        assert (t["loinc_code"] is None) == (t["loinc_long_name"] is None), t["code"]
    assert "tx.fhir.org" in doc["loinc_source"] and doc["seed_version"] == 2


async def test_seed_loads_and_is_idempotent(owner_conn):
    first = await load_seed()
    assert first == {"created": 72, "updated": 0, "unchanged": 0, "seed_version": 2}
    second = await load_seed()
    assert second == {"created": 0, "updated": 0, "unchanged": 72, "seed_version": 2}
    rows = (await owner_conn.execute(text("SELECT count(*), count(loinc_code), count(*) FILTER (WHERE is_panel) "
                                          "FROM catalogue_tests"))).one()
    assert tuple(rows) == (72, 66, 8)
    audits = (await owner_conn.execute(text(
        "SELECT detail FROM audit_events WHERE action = 'catalogue.seed_loaded' ORDER BY occurred_at"))).scalars().all()
    assert [a["created"] for a in audits] == [72, 0]


async def test_seed_corrects_a_changed_seed_entry_but_not_operator_entries(owner_conn):
    await load_seed()
    await owner_conn.execute(text("UPDATE catalogue_tests SET name = 'Wrong' WHERE code = 'HB'"))
    await owner_conn.execute(text("UPDATE catalogue_tests SET retired_at = now(), retired_by = 'ops:x' "
                                  "WHERE code = 'ESR'"))
    result = await load_seed()
    assert result["updated"] == 1
    names = dict((await owner_conn.execute(text("SELECT code, name FROM catalogue_tests"))).all())
    assert names["HB"] == "Haemoglobin"
    # A retired entry stays retired: the loader never brings a test back.
    assert (await owner_conn.execute(text(
        "SELECT retired_at IS NOT NULL FROM catalogue_tests WHERE code = 'ESR'"))).scalar_one() is True


async def test_panels_list_their_components(client, make_member_key):
    await load_seed()
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.get("/api/v1/catalogue/tests/LIPID", headers=H(lab))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_panel"] is True and body["components"] == ["CHOL", "HDL", "LDL_CALC", "TG"]
    assert body["loinc_code"] == "24331-1" and body["specimen"] == "SERUM" and body["retired"] is False
    single = (await client.get("/api/v1/catalogue/tests/HB", headers=H(lab))).json()
    assert single["components"] == [] and single["is_panel"] is False
    assert (await client.get("/api/v1/catalogue/tests/NOPE", headers=H(lab))).status_code == 404


async def test_pending_member_can_read_catalogue(client, make_member_key):
    await load_seed()
    pending_lab = await make_member_key("LAB", "Pending Lab – TEST ONLY")  # PENDING by default (R-02)
    r = await client.get("/api/v1/catalogue/tests", headers=H(pending_lab))
    assert r.status_code == 200 and r.json()["total"] == 72
    codes = [t["code"] for t in r.json()["items"]]
    assert codes == sorted(codes)  # stable order by code
    assert (await client.get("/api/v1/catalogue/tests")).status_code == 401


async def test_operator_adds_and_retires(client, operator_key, make_member_key, owner_conn):
    await load_seed()
    body = {"code": "TRYPSIN", "name": "Trypsin", "specimen": "SERUM", "loinc_code": None}
    r = await client.post("/api/v1/admin/catalogue/tests", json=body,
                          headers={**OP(operator_key), "Idempotency-Key": "add-trypsin-001"})
    assert r.status_code == 201, r.text
    replay = await client.post("/api/v1/admin/catalogue/tests", json=body,
                               headers={**OP(operator_key), "Idempotency-Key": "add-trypsin-001"})
    assert replay.status_code == 201 and replay.json()["id"] == r.json()["id"]
    dup = await client.post("/api/v1/admin/catalogue/tests", json=body, headers=OP(operator_key))
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "CODE_TAKEN"
    panel = await client.post("/api/v1/admin/catalogue/tests", json={
        "code": "PANCREAS", "name": "Pancreas panel", "specimen": "SERUM", "components": ["TRYPSIN", "GLU_R"]},
        headers=OP(operator_key))
    assert panel.status_code == 201 and panel.json()["components"] == ["GLU_R", "TRYPSIN"]
    nested = await client.post("/api/v1/admin/catalogue/tests", json={
        "code": "NESTED", "name": "Nested", "specimen": "SERUM", "components": ["LIPID", "HB"]},
        headers=OP(operator_key))
    assert nested.status_code == 422 and nested.json()["detail"]["code"] == "COMPONENT_IS_PANEL"
    bad_loinc = await client.post("/api/v1/admin/catalogue/tests", json={**body, "code": "X1", "loinc_code": "12345"},
                                  headers=OP(operator_key))
    assert bad_loinc.status_code == 422
    retired = await client.post("/api/v1/admin/catalogue/tests/TRYPSIN/retire", headers=OP(operator_key))
    assert retired.status_code == 200 and retired.json()["retired"] is True
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    listed = (await client.get("/api/v1/catalogue/tests", headers=H(lab))).json()
    assert "TRYPSIN" not in [t["code"] for t in listed["items"]]
    with_retired = (await client.get("/api/v1/catalogue/tests?include_retired=true", headers=H(lab))).json()
    assert "TRYPSIN" in [t["code"] for t in with_retired["items"]]
    actions = (await owner_conn.execute(text(
        "SELECT action FROM audit_events WHERE action LIKE 'catalogue.test_%' ORDER BY occurred_at"))).scalars().all()
    assert actions == ["catalogue.test_added", "catalogue.test_added", "catalogue.test_retired"]


async def test_retired_entries_are_never_deleted(owner_conn):
    privileges = (await owner_conn.execute(text(
        "SELECT has_table_privilege('network_app', 'catalogue_tests', 'DELETE'), "
        "has_table_privilege('network_app', 'catalogue_panel_items', 'DELETE')"))).one()
    assert tuple(privileges) == (False, False)


async def test_members_cannot_add_catalogue_entries(client, make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Lab – TEST ONLY")
    r = await client.post("/api/v1/admin/catalogue/tests", json={"code": "X1", "name": "X", "specimen": "SERUM"},
                          headers=H(lab))
    assert r.status_code == 403
    await make_user(lab.member_id, role="LAB_ADMIN", phone="+919000050001")
    s = await sign_in(client, "9000050001", "+919000050001")
    r = await client.post("/api/v1/admin/catalogue/tests", json={"code": "X1", "name": "X", "specimen": "SERUM"},
                          headers=B(s["session_token"]))
    assert r.status_code == 403


async def test_cli_loads_the_catalogue(owner_conn):
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-m", "app.cli", "load-catalogue", "--actor", "ops:test"], cwd=str(backend),
                       capture_output=True, text=True, env={**__import__("os").environ})
    assert r.returncode == 0, r.stderr
    assert "created 72" in r.stdout
    assert (await owner_conn.execute(text("SELECT count(*) FROM catalogue_tests"))).scalar_one() == 72
