"""Master toolbar Truck / Category: searchable multi-select → API values."""

from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tahmeed.services.accountant_service import _master_params, encode_multi_filter
from tahmeed.ui.widgets.multi_select_filter import MultiSelectFilterButton


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_encode_multi_filter() -> None:
    assert encode_multi_filter([]) == ""
    assert encode_multi_filter(["T1 ABC"]) == "T1 ABC"
    assert json.loads(encode_multi_filter(["T1 ABC", "T2 XYZ"])) == ["T1 ABC", "T2 XYZ"]
    params = _master_params(year=2026, truck=encode_multi_filter(["A", "B"]))
    assert json.loads(params["truck"]) == ["A", "B"]


def test_button_search_pick_apply_emits_and_labels() -> None:
    _app()
    btn = MultiSelectFilterButton("All Trucks", "trucks", title="Trucks")
    btn.set_values(["T1 ABC", "T2 XYZ", "T10 KLM"])
    fired: list = []
    btn.selection_changed.connect(lambda: fired.append(btn.selected()))
    assert btn.text().startswith("All Trucks")

    btn._open_popup()
    popup = btn._popup
    popup._search.setText("T1")  # matches T1 ABC + T10 KLM
    for i in range(popup._list.count()):
        if popup._list.item(i).text() == "T10 KLM":
            popup._list.item(i).setCheckState(Qt.Unchecked)
    popup._on_apply()

    assert fired == [["T1 ABC"]]
    assert btn.text().startswith("T1 ABC")

    btn._open_popup()
    btn._popup._on_select_all_clicked()  # untick all
    for i in range(btn._popup._list.count()):
        btn._popup._list.item(i).setCheckState(Qt.Checked)
    btn._popup._list.item(0).setCheckState(Qt.Unchecked)
    btn._popup._on_apply()
    assert len(btn.selected()) == 2
    assert btn.text().startswith("2 trucks")


def test_popup_has_no_sort_rows() -> None:
    _app()
    btn = MultiSelectFilterButton("All Categories", "categories")
    btn.set_values(["Fuel"])
    btn._open_popup()
    from PySide6.QtWidgets import QPushButton

    labels = [b.text() for b in btn._popup.findChildren(QPushButton)]
    assert not any("Sort" in t for t in labels)
    btn._popup.close()


def test_filter_bar_clear_resets_multiselects() -> None:
    _app()
    from tahmeed.ui.accountant.master_expenses import _FilterBar

    bar = _FilterBar()
    bar.populate_trucks(["T1 ABC", "T2 XYZ"])
    bar.populate_categories(["Fuel", "Parking"])
    bar._truck_cb.set_selected(["T1 ABC", "T2 XYZ"])
    bar._cat_cb.set_selected(["Fuel"])
    assert json.loads(bar.truck_filter()) == ["T1 ABC", "T2 XYZ"]
    assert bar.category_filter() == "Fuel"
    bar.clear_filters()
    assert bar.truck_filter() == ""
    assert bar.category_filter() == ""
