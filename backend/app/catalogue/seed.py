"""Load the versioned catalogue seed (``data/catalogue_v<n>.json``) — idempotent.

★ Inserts codes that are missing; corrects name / specimen / LOINC of SEED entries whose data changed; adds panel
  components that are missing. Never touches OPERATOR entries, never brings a retired entry back, never deletes.
★ A seed that would REMOVE a component from an existing panel is refused (the service role cannot delete rows on
  purpose: changing what a panel means is an owner decision, done with the owner role and a new code).
★ LOINC codes in the file were verified (see the file's ``loinc_source``); ``tests/test_catalogue.py`` pins the set.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditService
from app.catalogue.models import (
    FAMILY_RULE_RANK,
    CataloguePanelItem,
    CatalogueSource,
    CatalogueTest,
    FamilyRule,
    Specimen,
)

SEED_DIR = Path(__file__).resolve().parent / "data"
#: The current seed. Older files stay in the repository as history; loading one over a newer database is refused.
SEED_FILE = SEED_DIR / "catalogue_v3.json"


class SeedError(Exception):
    pass


def read_seed(path: Path = SEED_FILE) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    codes = [t["code"] for t in doc["tests"]]
    if len(codes) != len(set(codes)):
        raise SeedError("duplicate code in the seed")
    singles = {t["code"] for t in doc["tests"] if not t.get("components")}
    rules: dict[str, FamilyRule] = {}
    for t in doc["tests"]:
        Specimen(t["specimen"])
        # Plan 05 (P5-2): every seed entry states its family rule; a missing or unknown rule is refused.
        try:
            rules[t["code"]] = FamilyRule(t["family_rule"])
        except (KeyError, ValueError):
            raise SeedError(f"{t['code']} has no valid family_rule") from None
    for t in doc["tests"]:
        for component in t.get("components", []):
            if component not in singles:
                raise SeedError(f"panel {t['code']} names {component}, which is not a single test in the seed")
            if FAMILY_RULE_RANK[rules[t["code"]]] < FAMILY_RULE_RANK[rules[component]]:
                raise SeedError(f"panel {t['code']} is looser for families than its component {component}")
    return doc


async def load_catalogue(db: AsyncSession, actor: Any, path: Path = SEED_FILE) -> dict:
    """``actor`` is an ``audit.service.Actor`` (CLI) or an authenticated caller."""
    doc = read_seed(path)
    version = int(doc["seed_version"])
    stored = (await db.execute(select(func.max(CatalogueTest.seed_version)))).scalar_one()
    if stored is not None and version < stored:
        raise SeedError(f"seed v{version} is older than the loaded v{stored}; refusing to go back")
    existing = {t.code: t for t in (await db.execute(select(CatalogueTest).with_for_update())).scalars()}
    created = updated = unchanged = 0
    by_code: dict[str, CatalogueTest] = {}
    for entry in doc["tests"]:
        row = existing.get(entry["code"])
        specimen = Specimen(entry["specimen"])
        is_panel = bool(entry.get("components"))
        if row is None:
            row = CatalogueTest(code=entry["code"], name=entry["name"], specimen=specimen,
                                loinc_code=entry["loinc_code"], is_panel=is_panel, source=CatalogueSource.SEED,
                                seed_version=version, created_by=_handle(actor),
                                family_rule=FamilyRule(entry["family_rule"]))
            db.add(row)
            created += 1
        elif row.source == CatalogueSource.SEED:
            if row.is_panel != is_panel:
                raise SeedError(f"{entry['code']} would change between a test and a panel; use a new code")
            changes = {"name": entry["name"], "specimen": specimen, "loinc_code": entry["loinc_code"],
                       "family_rule": FamilyRule(entry["family_rule"])}
            if any(getattr(row, k) != v for k, v in changes.items()):
                for k, v in changes.items():
                    setattr(row, k, v)
                row.seed_version = version
                updated += 1
            else:
                unchanged += 1
        else:
            unchanged += 1  # an operator entry with the same code: left alone
        by_code[entry["code"]] = row
    await db.flush()
    current = {(i.panel_id, i.test_id) for i in (await db.execute(select(CataloguePanelItem))).scalars()}
    for entry in doc["tests"]:
        panel = by_code[entry["code"]]
        if panel.source != CatalogueSource.SEED or not entry.get("components"):
            continue
        wanted = {(panel.id, by_code[c].id) for c in entry["components"]}
        have = {pair for pair in current if pair[0] == panel.id}
        if have and have != wanted:
            # A panel's contents are frozen at creation (round 2; the database refuses it too): a new code instead.
            raise SeedError(f"the seed would change the contents of panel {entry['code']}; use a new code")
        if have:
            continue
        for panel_id, test_id in sorted(wanted - have):
            db.add(CataloguePanelItem(panel_id=panel_id, test_id=test_id))
    await db.flush()
    result = {"created": created, "updated": updated, "unchanged": unchanged, "seed_version": version}
    await AuditService(db).record(
        actor_key_id=getattr(actor, "key_id", None), actor_type=actor.actor_type,
        actor_user_id=getattr(actor, "actor_user_id", None), action="catalogue.seed_loaded",
        subject_type="catalogue", subject_id=f"seed-v{version}", detail=result)
    return result


def _handle(actor: Any) -> str:
    return str(getattr(actor, "actor_user_id", None) or getattr(actor, "key_id", None) or "seed")
