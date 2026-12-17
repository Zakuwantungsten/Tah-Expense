"""Popup sizing for long fuel-station file names in CheckableMultiCombo."""

import asyncio
from time import monotonic

from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QApplication

from tahmeed.ui.widgets.checkable_multi_combo import (
    CheckableMultiCombo,
    _POPUP_MAX_WIDTH,
    desired_popup_width,
)


def test_desired_popup_width_grows_for_long_file_names() -> None:
    _app = QApplication.instance() or QApplication([])
    fm = QFontMetrics(QFont("Segoe UI", 12))
    short = desired_popup_width(
        ["All File Names"], combo_width=180, font_metrics=fm,
    )
    long_name = (
        "INFINITY DIESEL RECONCILIATION 16th - 31st March 2026.xlsx"
    )
    long = desired_popup_width(
        ["All File Names", long_name], combo_width=180, font_metrics=fm,
    )
    assert short >= 180
    assert long > short
    assert long <= _POPUP_MAX_WIDTH
    assert _app is not None


def test_desired_popup_width_caps_extreme_names() -> None:
    _app = QApplication.instance() or QApplication([])
    fm = QFontMetrics(QFont("Segoe UI", 12))
    huge = "X" * 400
    width = desired_popup_width([huge], combo_width=180, font_metrics=fm)
    assert width == _POPUP_MAX_WIDTH
    assert _app is not None


def test_file_name_options_keep_full_tooltip() -> None:
    _app = QApplication.instance() or QApplication([])
    combo = CheckableMultiCombo("All File Names", noun_plural="file names")
    name = "Lake Zambia Diesel 1st - 15th April 2026 workbook.xlsx"
    combo.set_options([name], emit=False)
    item = combo.model().item(1)
    assert item is not None
    assert item.text() == name
    assert item.toolTip() == name
    assert _app is not None


def test_hide_popup_ignored_immediately_after_show() -> None:
    """Opening click must not dismiss the list (press-show / release-hide race)."""
    _app = QApplication.instance() or QApplication([])
    combo = CheckableMultiCombo("All Items", noun_plural="items")
    combo.set_options(["Fuel", "Parking"], emit=False)
    combo.showPopup()
    assert combo._popup_open
    combo.hidePopup()  # same-tick dismiss attempt
    assert combo._popup_open
    combo._block_hide_until = monotonic() - 1
    combo.hidePopup()
    assert not combo._popup_open
    assert _app is not None


def test_set_options_deferred_while_popup_open() -> None:
    _app = QApplication.instance() or QApplication([])
    combo = CheckableMultiCombo("All Items", noun_plural="items")
    combo.set_options(["A", "B"], emit=False)
    combo.showPopup()
    combo.set_options(["C", "D"], emit=False)
    # Still showing original rows; rebuild waits until hide is allowed.
    assert combo.model().item(1).text() == "A"
    assert combo._pending_options is not None
    combo._block_hide_until = monotonic() - 1
    combo.hidePopup()
    assert combo.model().item(1).text() == "C"
    assert combo.model().item(2).text() == "D"
    assert combo._pending_options is None
    assert _app is not None


def test_searchable_filters_rows_by_substring() -> None:
    """Entities catalog: typing hides All/Select row and non-matches."""
    _app = QApplication.instance() or QApplication([])
    combo = CheckableMultiCombo(
        "Select items…",
        noun_plural="items",
        searchable=True,
    )
    combo.set_options(["Parking Fee", "Fuel Diesel", "Toll Gate"], emit=False)
    combo.showPopup()
    combo._apply_row_filter("fuel")
    view = combo.view()
    # Row 1 is the "Select all N matching" action row of searchable lists.
    assert view.isRowHidden(0)  # Select… hidden while filtering
    assert view.isRowHidden(2)  # Parking Fee
    assert not view.isRowHidden(3)  # Fuel Diesel
    assert view.isRowHidden(4)  # Toll Gate
    combo._apply_row_filter("")
    assert not view.isRowHidden(0)
    assert view.isRowHidden(1)  # no search: no bulk row
    assert not view.isRowHidden(2)
    assert not view.isRowHidden(3)
    assert not view.isRowHidden(4)
    combo._block_hide_until = monotonic() - 1
    combo.hidePopup()
    assert _app is not None


def test_searchable_select_all_matching_ticks_only_matches() -> None:
    """Search, then tick every match at once (and untick them again)."""
    _app = QApplication.instance() or QApplication([])
    combo = CheckableMultiCombo("All", noun_plural="descriptions", searchable=True)
    combo.set_options(["DIESEL 100LTRS", "DIESEL 80LTRS", "TOLL GATE"], emit=False)
    combo.showPopup()
    combo._on_search_edited("diesel")
    view = combo.view()
    assert not view.isRowHidden(1)
    assert "2 matching" in combo.model().item(1).text()
    combo.select_matching()
    assert sorted(combo.selected_values()) == ["DIESEL 100LTRS", "DIESEL 80LTRS"]
    assert combo.model().item(1).text().startswith("✕")
    combo.select_matching()
    assert combo.selected_values() == []
    combo._block_hide_until = monotonic() - 1
    combo.hidePopup()
    assert _app is not None


def test_lazy_options_loader_fills_before_popup() -> None:
    """Phase 2: first ▾ open awaits distincts; later opens use the cache."""
    _app = QApplication.instance() or QApplication([])
    calls: list[int] = []

    async def loader():
        calls.append(1)
        return ["Fuel", "Parking"]

    combo = CheckableMultiCombo("All Items", noun_plural="items")
    combo.set_options_loader(loader)
    assert combo._options_stale is True

    asyncio.run(combo._lazy_load_and_show(combo._lazy_load_gen))
    assert calls == [1]
    assert combo._options_stale is False
    assert combo.model().item(1).text() == "Fuel"
    assert combo.model().item(2).text() == "Parking"

    # Cached — showPopup must not schedule another load.
    combo.showPopup()
    assert calls == [1]
    combo._block_hide_until = monotonic() - 1
    combo.hidePopup()

    combo.mark_options_stale()
    assert combo._options_stale is True
    combo._lazy_load_gen += 1
    asyncio.run(combo._lazy_load_and_show(combo._lazy_load_gen))
    assert calls == [1, 1]
    assert combo._options_stale is False
    assert _app is not None
