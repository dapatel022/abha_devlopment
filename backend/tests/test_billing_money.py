"""Plan 07 Task 1: paise arithmetic, India months and financial years, Indian rupee formatting, GSTIN and GST rules.
Pure functions — no database."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.errors import ApiError
from app.india import IndianState


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def test_round_half_up():
    from app.billing.money import round_half_up_div
    assert round_half_up_div(45_000, 10_000) == 5
    assert round_half_up_div(44_999, 10_000) == 4
    assert round_half_up_div(0, 7) == 0
    assert round_half_up_div(15, 10) == 2 and round_half_up_div(25, 10) == 3      # half-up, never banker's
    with pytest.raises(ValueError):
        round_half_up_div(-1, 10)
    with pytest.raises(ValueError):
        round_half_up_div(10, 0)


def test_tax_paise_values():
    from app.billing.money import tax_paise
    assert tax_paise(50, 900) == 5
    assert tax_paise(50, 1800) == 9
    assert tax_paise(100_000, 900) == 9_000
    assert tax_paise(101_900, 900) == 9_171
    assert tax_paise(199_900, 1800) == 35_982


def test_india_month_boundaries():
    from app.billing.money import india_date, india_month, month_start_utc, next_month
    assert india_month(_utc("2026-11-30T18:29:59Z")) == date(2026, 11, 1)
    assert india_month(_utc("2026-11-30T18:30:00Z")) == date(2026, 12, 1)
    assert india_month(_utc("2026-12-31T18:30:00Z")) == date(2027, 1, 1)
    assert india_date(_utc("2026-11-30T18:30:00Z")) == date(2026, 12, 1)
    with pytest.raises(ValueError):
        india_month(datetime(2026, 11, 30, 12, 0))
    assert month_start_utc(date(2026, 12, 1)) == datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)
    assert next_month(date(2026, 12, 1)) == date(2027, 1, 1)
    assert next_month(date(2026, 11, 1)) == date(2026, 12, 1)


def test_financial_year_boundaries():
    from app.billing.money import financial_year, fy_short
    assert financial_year(date(2027, 3, 31)) == "2026-27"
    assert financial_year(date(2027, 4, 1)) == "2027-28"
    assert financial_year(date(2099, 4, 1)) == "2099-00"
    assert fy_short("2026-27") == "2627"


def test_parse_month():
    from app.billing.money import format_month, month_label, parse_month
    assert parse_month("2026-11") == date(2026, 11, 1)
    assert format_month(date(2026, 11, 1)) == "2026-11"
    assert month_label(date(2026, 11, 1)) == "November 2026"
    for bad in ("2026-13", "26-11", "2026-11-01", "2026-1", "2026-00", "2026-11\n", "", "abcd-ef"):
        with pytest.raises(ApiError) as caught:
            parse_month(bad)
        assert (caught.value.status_code, caught.value.code, caught.value.field) == (422, "MONTH_INVALID", "month")


def test_format_inr():
    from app.billing.money import format_inr
    assert format_inr(0) == "₹0.00"
    assert format_inr(5) == "₹0.05"
    assert format_inr(120_242) == "₹1,202.42"
    assert format_inr(12_345_678) == "₹1,23,456.78"
    assert format_inr(10_000_000_000) == "₹10,00,00,000.00"
    assert format_inr(-2_000) == "-₹20.00"
    assert format_inr(99_999) == "₹999.99"
    assert format_inr(100_000) == "₹1,000.00"


def test_gstin_check_character():
    from app.billing.gst import gstin_valid
    for good in ("27AAPFU0939F1ZV", "29ABCDE1234F1ZW", "33ABCDE1234F1Z7", "29AAACN1234Q1Z6"):
        assert gstin_valid(good), good
    for bad in ("29ABCDE1234F1ZX", "99ABCDE1234F1ZW", "29abcde1234f1zw", "29ABCDE1234F1ZWW", "29ABCDE1234F1ZW\n",
                "", "28ABCDE1234F1ZW"):
        assert not gstin_valid(bad), bad


def test_gst_state_codes_cover_every_state():
    from app.billing.gst import GST_STATE_CODE, STATE_FOR_GST_CODE, gstin_state
    assert set(GST_STATE_CODE) == set(IndianState)
    assert len(set(GST_STATE_CODE.values())) == len(GST_STATE_CODE)
    assert {GST_STATE_CODE[s] for s in (IndianState.KA, IndianState.TN, IndianState.MH, IndianState.DL,
                                         IndianState.DH, IndianState.LA)} == {"29", "33", "27", "07", "26", "38"}
    assert all(STATE_FOR_GST_CODE[code] == state for state, code in GST_STATE_CODE.items())
    assert gstin_state("33ABCDE1234F1Z7") == IndianState.TN


def test_split_tax():
    from app.billing.gst import split_tax
    intra = split_tax(101_900, rate_bp=1800, supplier_gstin="29AAACN1234Q1Z6", supplier_state=IndianState.KA,
                      recipient_gstin="29ABCDE1234F1ZW", recipient_state=IndianState.KA)
    assert (intra.cgst_paise, intra.sgst_paise, intra.igst_paise) == (9_171, 9_171, 0)
    assert (intra.cgst_rate_bp, intra.sgst_rate_bp, intra.igst_rate_bp) == (900, 900, 0)
    assert intra.place_of_supply == IndianState.KA and intra.tax_paise == 18_342
    inter = split_tax(199_900, rate_bp=1800, supplier_gstin="29AAACN1234Q1Z6", supplier_state=IndianState.KA,
                      recipient_gstin=None, recipient_state=IndianState.TN)
    assert (inter.cgst_paise, inter.sgst_paise, inter.igst_paise, inter.igst_rate_bp) == (0, 0, 35_982, 1800)
    assert inter.place_of_supply == IndianState.TN
    # A lab whose GSTIN is registered in KA but whose address is TN: the GSTIN's state is the place of supply.
    by_gstin = split_tax(1_000, rate_bp=1800, supplier_gstin="29AAACN1234Q1Z6", supplier_state=IndianState.KA,
                         recipient_gstin="29ABCDE1234F1ZW", recipient_state=IndianState.TN)
    assert by_gstin.place_of_supply == IndianState.KA and by_gstin.igst_paise == 0
    none = split_tax(199_900, rate_bp=1800, supplier_gstin=None, supplier_state=IndianState.KA,
                     recipient_gstin="29ABCDE1234F1ZW", recipient_state=IndianState.KA)
    assert none.place_of_supply is None and none.tax_paise == 0
    assert (none.cgst_rate_bp, none.sgst_rate_bp, none.igst_rate_bp) == (0, 0, 0)
    small = split_tax(50, rate_bp=1800, supplier_gstin="29AAACN1234Q1Z6", supplier_state=IndianState.KA,
                      recipient_gstin=None, recipient_state=IndianState.KA)
    assert (small.cgst_paise, small.sgst_paise) == (5, 5) and small.tax_paise == 10
    small_inter = split_tax(50, rate_bp=1800, supplier_gstin="29AAACN1234Q1Z6", supplier_state=IndianState.KA,
                            recipient_gstin=None, recipient_state=IndianState.TN)
    assert small_inter.igst_paise == 9          # the documented 1-paisa difference (P7-14, Q-A4)


def test_billing_code_uses_no_float_or_true_division():
    """P7-15: integer paise only — no `/`, no float, no Decimal, no round() anywhere in app/billing."""
    root = Path(__file__).resolve().parents[1] / "app" / "billing"
    files = sorted(root.rglob("*.py"))
    assert files, "app/billing has no Python files"
    found = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Div):
                found.append(f"{path.name}:{node.lineno} true division")
            elif isinstance(node, ast.Name) and node.id in {"float", "Decimal"}:
                found.append(f"{path.name}:{node.lineno} {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr == "Decimal":
                found.append(f"{path.name}:{node.lineno} Decimal")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "round":
                found.append(f"{path.name}:{node.lineno} round()")
            elif isinstance(node, ast.Constant) and isinstance(node.value, float):
                found.append(f"{path.name}:{node.lineno} float literal")
    assert found == []
