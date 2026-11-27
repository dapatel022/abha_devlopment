"""Which catalogue tests a family app may order with no doctor (plan 05, ruling P5-2; owner decision OD-1).

★ Checked when a family order is created AND again at every send to a lab (the rule may have changed in between).
★ A POLICY list (``data/catalogue_v4.json``), not a clinical judgement; the codes are named in the refusal so the app
  can tell its user which tests need a doctor.
★ Review round 1 (G-4): SELF_ONLY tests (pregnancy, PSA) only when the account holder orders for themself.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.catalogue.models import CatalogueTest, FamilyRule
from app.errors import ApiError


def check_family_tests(tests: Iterable[CatalogueTest], *, minor: bool, self_order: bool) -> None:
    tests = list(tests)
    needs_doctor = sorted(t.code for t in tests if t.family_rule == FamilyRule.NOT_ALLOWED)
    if needs_doctor:
        raise ApiError(422, "TEST_NEEDS_A_DOCTOR",
                       "These tests need a doctor's order and cannot be ordered through a family app: "
                       + ", ".join(needs_doctor) + ".", "tests")
    if not self_order:
        self_only = sorted(t.code for t in tests if t.family_rule == FamilyRule.SELF_ONLY)
        if self_only:
            raise ApiError(422, "TEST_ONLY_FOR_SELF",
                           "These tests can be ordered through a family app only by the account holder for "
                           "themself (the patient orders them in their own account): " + ", ".join(self_only) + ".",
                           "tests")
    if minor:
        adults_only = sorted(t.code for t in tests if t.family_rule == FamilyRule.ADULTS_ONLY)
        if adults_only:
            raise ApiError(422, "TEST_NOT_FOR_MINORS",
                           "These tests cannot be ordered through a family app for a patient under 18: "
                           + ", ".join(adults_only) + ".", "tests")
