"""Excel ▾ popup Apply must send exactly what the user ticked (Excel semantics).

Regression: searching inside the popup then Apply used to keep every value
hidden by the search (→ "many results" / "all results"), and an async
full-list load wiped the user's ticks.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tahmeed.ui.widgets.excel_column_filter import ExcelColumnFilterPopup

_VALUES = {"150,000", "1,500,000", "2,000", "25,000", "150,500"}


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _popup(values=_VALUES, current=None, **kw) -> tuple:
    _app()
    p = ExcelColumnFilterPopup(set(values), set(current or ()), **kw)
    out: list = []
    p.applied.connect(lambda s: out.append(set(s)))
    return p, out


def _tick(p, text: str, on: bool = True) -> None:
    for i in range(p._list.count()):
        it = p._list.item(i)
        if it.text() == text:
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
            return
    raise AssertionError(f"{text!r} not visible")


def test_search_then_apply_keeps_only_matches() -> None:
    p, out = _popup()
    p._search.setText("1,500,000")
    p._on_apply()
    assert out == [{"1,500,000"}]


def test_search_untick_all_tick_one() -> None:
    p, out = _popup()
    p._search.setText("150")
    p._on_select_all_clicked()  # all visible ticked → unticks them
    _tick(p, "150,000")
    p._on_apply()
    assert out == [{"150,000"}]


def test_no_search_untick_all_tick_one() -> None:
    p, out = _popup()
    p._on_select_all_clicked()
    _tick(p, "150,000")
    p._on_apply()
    assert out == [{"150,000"}]


def test_all_ticked_without_search_means_no_filter() -> None:
    p, out = _popup()
    p._on_apply()
    assert out == [set()]


def test_nothing_ticked_disables_apply() -> None:
    p, out = _popup()
    p._on_select_all_clicked()
    assert p._apply_btn.isEnabled() is False
    p._on_apply()
    assert out == []


def test_select_all_from_unchecked_ticks_everything() -> None:
    p, _ = _popup()
    p._on_select_all_clicked()  # → none
    p._on_select_all_clicked()  # → all (tristate must not swallow this)
    assert all(
        p._list.item(i).checkState() == Qt.Checked for i in range(p._list.count())
    )


def test_async_load_keeps_inclusion_ticks() -> None:
    p, out = _popup({"150,000", "2,000"}, loading=True)
    p._on_select_all_clicked()
    _tick(p, "150,000")
    p.replace_values(_VALUES | {"9,999"})
    p._on_apply()
    assert out == [{"150,000"}]


def test_async_load_keeps_exclusion_ticks() -> None:
    p, out = _popup({"150,000", "2,000", "25,000"}, loading=True)
    _tick(p, "2,000", False)
    p.replace_values(_VALUES | {"9,999"})
    p._on_apply()
    assert out == [(_VALUES | {"9,999"}) - {"2,000"}]


def test_async_load_during_search_keeps_search_ticks() -> None:
    p, out = _popup({"150,000"}, loading=True)
    p._search.setText("150")
    p.replace_values(_VALUES)
    _tick(p, "150,500", False)
    p._on_apply()
    assert out == [{"150,000"}]


def test_existing_filter_prechecked_and_editable() -> None:
    p, out = _popup(current={"2,000"})
    _tick(p, "25,000")
    p._on_apply()
    assert out == [{"2,000", "25,000"}]


def test_clearing_search_restores_base_ticks() -> None:
    p, out = _popup()
    p._on_select_all_clicked()
    _tick(p, "2,000")
    p._search.setText("150")
    p._search.setText("")
    p._on_apply()
    assert out == [{"2,000"}]


def test_number_columns_sort_numerically() -> None:
    p, _ = _popup(sort_kind="number")
    assert p._all_values == ["2,000", "25,000", "150,000", "150,500", "1,500,000"]


def test_amount_search_ignores_commas() -> None:
    vals = {"-1,650,000", "1,500,000", "150,000", "2,000.50"}
    for needle, want in [
        ("1650000", {"-1,650,000"}),
        ("1,650,000", {"-1,650,000"}),
        ("1650", {"-1,650,000"}),
        ("1500000", {"1,500,000"}),
        ("2000.5", {"2,000.50"}),
        ("150000", {"150,000", "1,500,000"}),  # substring, like Excel
    ]:
        p, out = _popup(vals, sort_kind="number")
        p._search.setText(needle)
        p._on_apply()
        assert out == [want], needle


def test_text_columns_keep_plain_search() -> None:
    p, _ = _popup({"A,B", "AB"})
    p._search.setText("AB")
    visible = {p._list.item(i).text() for i in range(p._list.count())}
    assert visible == {"AB"}
