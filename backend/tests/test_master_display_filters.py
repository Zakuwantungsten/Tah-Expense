"""Master ▾ filters match exactly what each grid cell displays.

Every label the server offers in a ▾ list must select exactly the rows whose
cell shows that label — no more (the "picked one amount, got many" bug) and
no fewer (rounded TZS / amount_usd / receipt variants silently dropped).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pytest

from app.accountant_master_ops import (
    build_master_query,
    master_amount_labels,
    master_item_label_clause,
    master_receipt_label,
    master_receipt_label_clause,
    master_ref_float_label_clause,
    master_tzs_label_clause,
    master_usd_label_clause,
)

_MISSING = object()


# ── Minimal evaluator with real MongoDB semantics for the operators used ─────

def _get(doc: dict, key: str) -> Any:
    return doc.get(key, _MISSING)


def _is_null(v: Any) -> bool:
    return v is _MISSING or v is None


def _eq(actual: Any, expected: Any) -> bool:
    if expected is None:
        return _is_null(actual)
    return actual is not _MISSING and actual == expected


def _regex_ok(actual: Any, pattern: Any, options: str = "") -> bool:
    if not isinstance(actual, str):
        return False
    if isinstance(pattern, re.Pattern):
        return pattern.search(actual) is not None
    flags = re.I if "i" in (options or "") else 0
    return re.search(pattern, actual, flags) is not None


def _field_ok(actual: Any, cond: Any) -> bool:
    if isinstance(cond, re.Pattern):
        return _regex_ok(actual, cond)
    if not isinstance(cond, dict) or not any(k.startswith("$") for k in cond):
        return _eq(actual, cond)
    for op, val in cond.items():
        if op == "$in":
            if not any(_eq(actual, v) for v in val):
                return False
        elif op == "$nin":
            if any(_eq(actual, v) for v in val):
                return False
        elif op == "$ne":
            if _eq(actual, val):
                return False
        elif op == "$regex":
            if not _regex_ok(actual, val, cond.get("$options", "")):
                return False
        elif op == "$options":
            continue
        elif op == "$not":
            if _field_ok(actual, val):
                return False
        elif op in ("$gte", "$lte", "$gt", "$lt"):
            if _is_null(actual):
                return False
            if op == "$gte" and not actual >= val:
                return False
            if op == "$lte" and not actual <= val:
                return False
            if op == "$gt" and not actual > val:
                return False
            if op == "$lt" and not actual < val:
                return False
        else:
            raise AssertionError(f"evaluator: unsupported {op}")
    return True


def _expr(doc: dict, expr: Any) -> Any:
    if isinstance(expr, str) and expr.startswith("$"):
        v = _get(doc, expr[1:])
        return None if v is _MISSING else v
    if isinstance(expr, dict):
        (op, args), = expr.items()
        if op == "$ne":
            return _expr(doc, args[0]) != _expr(doc, args[1])
        if op == "$not":
            return not _expr(doc, args)
        if op == "$in":
            return _expr(doc, args[0]) in args[1]
        if op == "$toLower":
            return str(_expr(doc, args) or "").lower()
        if op == "$ifNull":
            v = _expr(doc, args[0])
            return _expr(doc, args[1]) if v is None else v
        raise AssertionError(f"evaluator: unsupported expr {op}")
    return expr


def matches(doc: dict, query: dict) -> bool:
    for key, cond in query.items():
        if key == "$and":
            if not all(matches(doc, c) for c in cond):
                return False
        elif key == "$or":
            if not any(matches(doc, c) for c in cond):
                return False
        elif key == "$nor":
            if any(matches(doc, c) for c in cond):
                return False
        elif key == "$expr":
            if not _expr(doc, cond):
                return False
        elif not _field_ok(_get(doc, key), cond):
            return False
    return True


# ── Grid display (desktop client is the source of truth) ─────────────────────

def _client_cells(doc: dict) -> tuple[str, str]:
    # Parity with the desktop grid needs PySide6 (absent in the API image).
    pytest.importorskip("PySide6")
    from tahmeed.models.transaction import Transaction
    from tahmeed.ui.accountant.master_ledger_table import _amount_cells

    tx = Transaction(
        date=datetime(2026, 3, 1),
        description="x",
        truck_number="",
        amount=doc.get("amount") or 0.0,
        currency=doc.get("currency"),
    )
    tx.amount_usd = doc.get("amount_usd")
    return _amount_cells(tx)


_AMOUNT_DOCS = [
    {"_id": 1, "currency": "TZS", "amount": 150000.0},
    {"_id": 2, "currency": "TZS", "amount": 150000.4},   # displays 150,000
    {"_id": 3, "currency": "tzs", "amount": 1500000.0},
    {"_id": 4, "amount": 150000.0},                       # no currency → TZS
    {"_id": 5, "currency": None, "amount": 2000.0},
    {"_id": 6, "currency": "USD", "amount": 150000.0},    # USD, not TZS
    {"_id": 7, "currency": "USD", "amount": 25.5, "amount_usd": 25.5},
    {"_id": 8, "currency": "TZS", "amount": 65000.0, "amount_usd": 25.5},
    {"_id": 9, "currency": "ZMW", "amount": 150000.0},    # 'ZMW 150,000.00'
    {"_id": 10, "currency": "USD", "amount": 99.999},     # displays 100.00
    {"_id": 11, "currency": "TZS", "amount": -150000.0},
    {"_id": 12, "currency": "USD", "amount": 9000.0, "amount_usd": 3.5},
]


def _cells(doc: dict) -> tuple[str, str]:
    return master_amount_labels(
        doc.get("currency"), doc.get("amount"), doc.get("amount_usd")
    )


@pytest.mark.parametrize("doc", _AMOUNT_DOCS, ids=lambda d: str(d["_id"]))
def test_server_amount_labels_match_grid(doc: dict) -> None:
    assert _cells(doc) == _client_cells(doc)


@pytest.mark.parametrize("col", [0, 1], ids=["tzs", "usd"])
def test_every_amount_label_selects_exactly_its_rows(col: int) -> None:
    build = master_tzs_label_clause if col == 0 else master_usd_label_clause
    labels = {_cells(d)[col] for d in _AMOUNT_DOCS} - {""}
    assert labels
    for label in labels:
        clause = build([label])
        got = {d["_id"] for d in _AMOUNT_DOCS if matches(d, clause)}
        want = {d["_id"] for d in _AMOUNT_DOCS if _cells(d)[col] == label}
        assert got == want, label


def test_multi_select_amounts_is_union_only() -> None:
    clause = master_tzs_label_clause(["150,000", "2,000"])
    got = {d["_id"] for d in _AMOUNT_DOCS if matches(d, clause)}
    assert got == {1, 2, 4, 5}


# ── ITEM ──────────────────────────────────────────────────────────────────────

_ITEM_DOCS = [
    {"_id": 1, "item": "Fuel", "category_name": "Fuel"},
    {"_id": 2, "item": "Fuel", "category_name": "Diesel"},
    {"_id": 3, "item": "", "category_name": "Fuel"},
    {"_id": 4, "category_name": "Fuel"},
    {"_id": 5, "item": "Tyres", "category_name": "Fuel"},  # shows Tyres
]


def test_item_filter_matches_displayed_item() -> None:
    clause = master_item_label_clause(["Fuel"])
    got = {d["_id"] for d in _ITEM_DOCS if matches(d, clause)}
    assert got == {1, 2, 3, 4}


# ── RECEIPT ───────────────────────────────────────────────────────────────────

_RAW_STATUSES = [
    None, "", "pending", "Pending", "receipt", "Receipt", "required", "yes",
    "1", "received", "Received", "partially received", "rcvd", "have receipt",
    "missing", "no_receipt", "No Receipt", "no", "n/a", "none", "weird",
]


def _client_receipt_label(raw: Any) -> str:
    # Parity with the desktop grid needs PySide6 (absent in the API image).
    pytest.importorskip("PySide6")
    from tahmeed.ui.accountant.master_ledger_table import (
        _RECEIPT_MAP,
        _normalize_receipt,
    )

    return _RECEIPT_MAP[_normalize_receipt(raw)][0]


@pytest.mark.parametrize("raw", _RAW_STATUSES)
def test_server_receipt_label_matches_grid(raw: Any) -> None:
    assert master_receipt_label(raw) == _client_receipt_label(raw)


def test_every_receipt_label_selects_exactly_its_rows() -> None:
    docs = [{"_id": i, "receipt_status": s} for i, s in enumerate(_RAW_STATUSES)]
    docs.append({"_id": 999})  # field missing → Pending
    for label in {"Pending", "Receipt", "Received", "Missing", "No Receipt"}:
        clause = master_receipt_label_clause([label])
        got = {d["_id"] for d in docs if matches(d, clause)}
        want = {
            d["_id"] for d in docs
            if master_receipt_label(d.get("receipt_status")) == label
        }
        assert got == want, label


# ── REF_FLOAT ─────────────────────────────────────────────────────────────────

def test_refund_to_float_only_when_cell_shows_it() -> None:
    docs = [
        {"_id": 1, "notes_flag": True},
        {"_id": 2, "notes_flag": True, "ref_float": ""},
        {"_id": 3, "notes_flag": True, "ref_float": "F-12"},  # shows F-12
        {"_id": 4, "ref_float": "refund to float"},
        {"_id": 5, "ref_float": "f-12"},
    ]
    refund = master_ref_float_label_clause(["REFUND TO FLOAT"])
    assert {d["_id"] for d in docs if matches(d, refund)} == {1, 2, 4}
    ref = master_ref_float_label_clause(["F-12"])
    assert {d["_id"] for d in docs if matches(d, ref)} == {3, 5}


# ── Through the real query builder ───────────────────────────────────────────

def _q(column_filters: dict) -> dict:
    return build_master_query(
        year=2026, month=0, search="", truck="", category="", receipt="",
        column_filters=column_filters,
    )


def _row(i: int, **kw: Any) -> dict:
    base = {
        "_id": i,
        "verified": True,
        "date": datetime(2026, 5, 1),
        "currency": "TZS",
        "amount": 1000.0,
    }
    base.update(kw)
    return base


def test_builder_text_filters_are_exact() -> None:
    docs = [
        _row(1, description="DIESEL"),
        _row(2, description="diesel"),
        _row(3, description="DIESEL TOP UP"),
    ]
    q = _q({"description": ["DIESEL"]})
    assert {d["_id"] for d in docs if matches(d, q)} == {1}


def test_builder_combines_columns_with_and() -> None:
    docs = [
        _row(1, amount=150000.0, truck_number="T1 ABC"),
        _row(2, amount=150000.0, truck_number="T2 XYZ"),
        _row(3, amount=2000.0, truck_number="T1 ABC"),
    ]
    q = _q({"tzs": ["150,000"], "truck_number": ["T1 ABC"]})
    assert {d["_id"] for d in docs if matches(d, q)} == {1}


def test_builder_unmatchable_labels_return_no_rows() -> None:
    q = _q({"tzs": ["not-a-number"]})
    assert not matches(_row(1), q)


# ── Toolbar Truck / Category multi-select ────────────────────────────────────

def _qt(truck: str = "", category: str = "") -> dict:
    return build_master_query(
        year=2026, month=0, search="", truck=truck, category=category, receipt="",
    )


def test_parse_multi_param_plain_and_json() -> None:
    from app.accountant_master_ops import parse_multi_param

    assert parse_multi_param("") == []
    assert parse_multi_param("T1 ABC") == ["T1 ABC"]
    assert parse_multi_param('["T1 ABC", "T2 XYZ", "T1 ABC", " "]') == [
        "T1 ABC", "T2 XYZ",
    ]
    assert parse_multi_param("[not json") == ["[not json"]


def test_toolbar_multi_truck_selects_union() -> None:
    docs = [
        _row(1, truck_number="T1 ABC"),
        _row(2, truck_number="T2 XYZ"),
        _row(3, truck_number="T3 QQQ"),
    ]
    q = _qt(truck='["T1 ABC", "T2 XYZ"]')
    assert {d["_id"] for d in docs if matches(d, q)} == {1, 2}
    single = _qt(truck="T3 QQQ")
    assert {d["_id"] for d in docs if matches(d, single)} == {3}


def test_toolbar_multi_category_selects_union() -> None:
    docs = [
        _row(1, category_name="Fuel"),
        _row(2, category_name="Parking"),
        _row(3, category_name="Tyres"),
    ]
    q = _qt(category='["Fuel", "Tyres"]')
    assert {d["_id"] for d in docs if matches(d, q)} == {1, 3}
    single = _qt(category="parking")  # legacy single value stays case-insensitive
    assert {d["_id"] for d in docs if matches(d, single)} == {2}
